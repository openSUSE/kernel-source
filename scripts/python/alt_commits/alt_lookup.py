import argparse
import os
import re
import subprocess
import sys
import time
from collections import Counter
from typing import List, Iterable, Set, Tuple, Optional

from alt_commits.alt_lib import (
    ALGORITHM_VERSION,
    DETECTION_LABELS,
    format_size,
    get_db_algorithm_version,
    get_db_connection,
    load_ignored_shas,
    resolve_db_path,
)

EXAMPLES_TEXT = """examples:
  alt-lookup e4e9b9248ff       # Lookup sibling hashes for a commit SHA (default: types 1-3)
  alt-lookup e4e9b9248ff 1042a  # Compare two SHAs (exits with code 0 on match, 1 otherwise)
  alt-lookup g1042             # Lookup all hashes in Group #1042 (must use 'g' prefix)
  alt-lookup stats             # Show database statistics
  alt-lookup --db custom.db --ignored custom_ign.txt g22 # Custom DB and ignored files
"""

class CmdResult:
    def __init__(self, retcode: int):
        self.retcode = retcode

def parse_detection_types(val: str) -> Set[int]:
    """Parses detection types parameter (e.g. '3' -> {1, 2, 3} or '1,2' -> {1, 2})."""
    if not val:
        return {1, 2, 3}
    val = val.strip()
    if val.isdigit():
        n = int(val)
        return set(range(1, min(max(1, n) + 1, 4)))

    res = set()
    for item in re.split(r"[, ]+", val):
        if item.isdigit():
            dt = int(item)
            if 1 <= dt <= 3:
                res.add(dt)
    return res if res else {1, 2, 3}


def build_dt_clause(allowed_types: Set[int]) -> Tuple[str, Iterable[int]]:
    """Generates SQL WHERE fragment and parameter list for detection_type filtering."""
    if not allowed_types:
        return "", []
    placeholders = ",".join("?" for _ in allowed_types)
    return f"detection_type IN ({placeholders})", sorted(allowed_types)


def check_and_auto_scan(db_path: str, no_scan: bool = False) -> None:
    """Triggers alt-scan if db_path does not exist, has an outdated algorithm version, or is older than 1 week (7 days)."""
    if no_scan:
        if os.path.exists(db_path) and get_db_algorithm_version(db_path) < ALGORITHM_VERSION:
            sys.stderr.write(
                f"Warning: Database algorithm version is outdated (DB: {get_db_algorithm_version(db_path)}, "
                f"Current: {ALGORITHM_VERSION}). Results may be inaccurate.\n"
            )
        return

    ONE_WEEK_SECONDS = 7 * 24 * 3600
    should_scan = False
    needs_rebuild = False

    if not os.path.exists(db_path):
        should_scan = True
        needs_rebuild = True
    else:
        if get_db_algorithm_version(db_path) < ALGORITHM_VERSION:
            should_scan = True
            needs_rebuild = True
        else:
            try:
                mtime = os.path.getmtime(db_path)
                if (time.time() - mtime) > ONE_WEEK_SECONDS:
                    should_scan = True
            except Exception:
                pass

    if should_scan:
        script_dir = os.path.dirname(os.path.abspath(sys.argv[0]))
        local_scan = os.path.join(script_dir, "alt-scan")
        if os.path.exists(local_scan) and os.access(local_scan, os.X_OK):
            cmd = [local_scan, "--db", db_path]
        elif os.path.exists(local_scan):
            cmd = [sys.executable, local_scan, "--db", db_path]
        else:
            cmd = ["alt-scan", "--db", db_path]

        if needs_rebuild:
            cmd.append("--rebuild")

        cmd.append("--quiet")

        try:
            subprocess.run(cmd, check=True)
        except Exception as e:
            sys.stderr.write(f"Warning: Failed to run alt-scan automatically: {e}\n")


def resolve_sha_group(db_path: str, query_hash: str, ignored_shas: Set[str], allowed_types: Set[int]) -> Optional[int]:
    """Resolves a full or short SHA to its group_id, ignoring ignored SHAs and unallowed detection types."""
    if not os.path.exists(db_path):
        sys.stderr.write(f"Error: Database file '{db_path}' not found.\n")
        return None

    clean_hash = query_hash.strip().lower()

    if not all(c in "0123456789abcdef" for c in clean_hash):
        sys.stderr.write(f"Error: '{query_hash}' is not a valid hexadecimal commit SHA.\n")
        return None

    if clean_hash in ignored_shas and len(clean_hash) == 40:
        sys.stderr.write(f"Error: Commit SHA '{clean_hash}' not found in database.\n")
        return None

    conn = get_db_connection(db_path)
    cur = conn.cursor()

    dt_clause, dt_params = build_dt_clause(allowed_types)

    if len(clean_hash) < 40:
        query = "SELECT hex(hash_value) FROM hashes WHERE hex(hash_value) LIKE ?"
        params: List[str|int] = [clean_hash.upper() + "%"]
        if dt_clause:
            query += f" AND {dt_clause}"
            params.extend(dt_params)

        cur.execute(query, params)
        matches = [r[0].lower() for r in cur.fetchall() if r[0].lower() not in ignored_shas]

        if not matches:
            sys.stderr.write(f"Error: No commits matching prefix '{clean_hash}' found.\n")
            conn.close()
            return None
        elif len(matches) > 1:
            sys.stderr.write(f"Error: Ambiguous prefix '{clean_hash}' matches {len(matches)} commits.\n")
            conn.close()
            return None
        else:
            clean_hash = matches[0]

    target_blob = bytes.fromhex(clean_hash)
    query = "SELECT group_id FROM hashes WHERE hash_value = ?"
    query_params: List[object] = [target_blob]
    if dt_clause:
        query += f" AND {dt_clause}"
        query_params.extend(dt_params)

    cur.execute(query, query_params)
    row = cur.fetchone()
    conn.close()

    if not row or clean_hash in ignored_shas:
        sys.stderr.write(f"Error: Commit SHA '{clean_hash}' not found in database.\n")
        return None

    return int(row[0])


def compare_shas(db_path: str, sha1: str, sha2: str, ignored_shas: Set[str], allowed_types: Set[int]) -> CmdResult:
    """Checks if two SHAs belong to the same group and exits with 0 on match or 1 on mismatch."""
    group1 = resolve_sha_group(db_path, sha1, ignored_shas, allowed_types)
    if group1 is None:
        return CmdResult(2)
    group2 = resolve_sha_group(db_path, sha2, ignored_shas, allowed_types)
    if group2 is None:
        return CmdResult(2)

    if group1 == group2:
        return CmdResult(0)
    else:
        return CmdResult(1)


def lookup_group(db_path: str, group_id: int, ignored_shas: Set[str], allowed_types: Set[int]) -> CmdResult:
    """Prints all non-ignored commit hashes belonging to a specific group_id."""
    if not os.path.exists(db_path):
        sys.stderr.write(f"Error: Database file '{db_path}' not found.\n")
        return CmdResult(42)

    conn = get_db_connection(db_path)
    cur = conn.cursor()

    dt_clause, dt_params = build_dt_clause(allowed_types)
    query = "SELECT hex(hash_value) FROM hashes WHERE group_id = ?"
    params = [group_id]
    if dt_clause:
        query += f" AND {dt_clause}"
        params.extend(dt_params)

    cur.execute(query, params)
    rows = cur.fetchall()
    conn.close()

    for r in rows:
        sha = r[0].lower()
        if sha not in ignored_shas:
            sys.stdout.write(f"{sha}\n")

    return CmdResult(0)


def lookup_hash(db_path: str, query_hash: str, ignored_shas: Set[str], allowed_types: Set[int]) -> CmdResult:
    """Prints all sibling non-ignored hashes sharing a group with target SHA."""
    group_id = resolve_sha_group(db_path, query_hash, ignored_shas, allowed_types)
    if group_id is None:
        return CmdResult(1)

    conn = get_db_connection(db_path)
    cur = conn.cursor()

    clean_hash = query_hash.strip().lower()
    dt_clause, dt_params = build_dt_clause(allowed_types)

    query = "SELECT hex(hash_value) FROM hashes WHERE group_id = ? AND hex(hash_value) NOT LIKE ?"
    params = [group_id, clean_hash + "%"]
    if dt_clause:
        query += f" AND {dt_clause}"
        params.extend(dt_params)

    cur.execute(query, params)
    results = cur.fetchall()
    conn.close()

    for r in results:
        sha = r[0].lower()
        if sha not in ignored_shas:
            sys.stdout.write(f"{sha}\n")

    return CmdResult(0)


def smart_lookup(db_path: str, target: str, ignored_shas: Set[str], allowed_types: Set[int]) -> CmdResult:
    """Automatically detects whether target is a Group ID ('g' prefix) or commit SHA."""
    clean = target.strip().lower()

    # Group IDs MUST be specified with the 'g' prefix (e.g., 'g1042')
    if clean.startswith("g"):
        gid_str = clean[1:]
        if gid_str.isdigit():
            return lookup_group(db_path, int(gid_str), ignored_shas, allowed_types)
        else:
            sys.stderr.write(f"Error: Invalid group ID format '{target}'. Expected g<number> (e.g., 'g1042').\n")
            return CmdResult(3)

    # All non-g targets are treated strictly as commit SHAs or SHA prefixes
    return lookup_hash(db_path, clean, ignored_shas, allowed_types)


def show_stats(db_path: str, ignored_path: str, ignored_shas: Set[str], allowed_types: Set[int]) -> CmdResult:
    """Displays statistics excluding ignored commit SHAs and unallowed detection types."""
    if not os.path.exists(db_path):
        sys.stderr.write(f"Error: Database file '{db_path}' not found.\n")
        return CmdResult(42)

    where_conditions = []
    params: List[object] = []

    if allowed_types:
        dt_placeholders = ",".join("?" for _ in allowed_types)
        where_conditions.append(f"detection_type IN ({dt_placeholders})")
        params.extend(sorted(allowed_types))

    where_clause = " WHERE " + " AND ".join(where_conditions) if where_conditions else ""

    conn = get_db_connection(db_path)
    cur = conn.cursor()

    cur.execute(
        f"SELECT lower(hex(hash_value)), group_id, detection_type FROM hashes {where_clause}",
        params,
    )
    rows = cur.fetchall()

    filtered_rows = [r for r in rows if r[0] not in ignored_shas]
    total_hashes = len(filtered_rows)

    group_counts = Counter(r[1] for r in filtered_rows)
    total_groups = len(group_counts)
    type_counts = Counter(r[2] for r in filtered_rows)

    min_sz, max_sz, avg_sz = (0, 0, 0.0)
    top_groups: List[Tuple[int, int]] = []

    if total_groups > 0:
        sizes = list(group_counts.values())
        min_sz = min(sizes)
        max_sz = max(sizes)
        avg_sz = sum(sizes) / len(sizes)
        top_groups = group_counts.most_common(5)

    cur.execute("SELECT value FROM state WHERE key = 'last_commit'")
    row = cur.fetchone()
    last_commit = row[0] if row else "None"

    cur.execute("SELECT value FROM state WHERE key = 'algorithm_version'")
    row = cur.fetchone()
    algo_ver = row[0] if row else "None"

    db_size = os.path.getsize(db_path)
    conn.close()

    allowed_str = ", ".join(str(t) for t in sorted(allowed_types))

    print("=============================================")
    print("        DATABASE METRICS & STATISTICS        ")
    print("=============================================")
    print(f"Database Path:        {os.path.abspath(db_path)}")
    print(f"Ignored Path:         {os.path.abspath(ignored_path)}")
    print(f"File Size:            {format_size(db_size)}")
    print(f"Algorithm Version:    {algo_ver} (Current: {ALGORITHM_VERSION})")
    print(f"Active Types Filter:  [{allowed_str}]")
    print(f"Last Checkpoint SHA:  {last_commit}")
    print(f"Ignored SHAs:         {len(ignored_shas):,}")
    print("---------------------------------------------")
    print(f"Total Linked Hashes:  {total_hashes:,}")
    print(f"Total Unique Groups:  {total_groups:,}")
    print("---------------------------------------------")
    print("Detection Type Breakdown:")

    if total_hashes > 0:
        for dt_code in sorted(allowed_types):
            label = DETECTION_LABELS.get(dt_code, f"Unknown Type #{dt_code}")
            cnt = type_counts.get(dt_code, 0)
            pct = (cnt / total_hashes) * 100.0
            print(f"  - {label:<30}: {cnt:>8,} ({pct:5.1f}%)")
    else:
        print("  (No entry records matching filter criteria)")

    if total_groups > 0:
        print("---------------------------------------------")
        print(f"Min Group Size:       {min_sz}")
        print(f"Max Group Size:       {max_sz}")
        print(f"Avg Group Size:       {avg_sz:.2f} hashes/group")
        print("---------------------------------------------")
        print("Top 5 Largest Commit Groups:")
        for gid, count in top_groups:
            print(f"  - Group #{gid}: {count} commits")
    print("=============================================")
    return CmdResult(0)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Query cherry-pick commit groups from SQLite.",
        epilog=EXAMPLES_TEXT,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "targets",
        nargs="*",
        help="Commit SHA(s), Group ID (e.g. 'g1042'), or 'stats'. Pass two SHAs to compare.",
    )
    parser.add_argument(
        "--db",
        default=None,
        help="Path to the SQLite database file (defaults to .git/alt-commits.db in kernel-source repo).",
    )
    parser.add_argument(
        "--ignored",
        default=None,
        help="Path to ignored SHAs text file (defaults to scripts/alt-commits/alt-commits-ignored.txt).",
    )
    parser.add_argument(
        "-t",
        "--types",
        "--detection-types",
        default="3",
        help="How many top detection types to include (e.g. '3' for types 1-3) or explicit list (default: 3).",
    )
    parser.add_argument(
        "-g",
        "--group",
        type=int,
        help="Lookup all hashes for a specific Group ID directly.",
    )
    parser.add_argument(
        "--no-scan",
        action="store_true",
        help="Do not run alt-scan automatically even if DB is missing, outdated, or older than 1 week.",
    )

    args = parser.parse_args()
    db_path = resolve_db_path(args.db)
    check_and_auto_scan(db_path, args.no_scan)

    ignored_shas, ignored_path = load_ignored_shas(args.ignored)
    allowed_types = parse_detection_types(args.types)

    if args.group is not None:
        return lookup_group(db_path, args.group, ignored_shas, allowed_types).retcode
    elif len(args.targets) == 2:
        return compare_shas(db_path, args.targets[0], args.targets[1], ignored_shas, allowed_types).retcode
    elif len(args.targets) == 1:
        if args.targets[0] == "stats":
            return show_stats(db_path, ignored_path, ignored_shas, allowed_types).retcode
        else:
            return smart_lookup(db_path, args.targets[0], ignored_shas, allowed_types).retcode
    else:
        parser.print_help(sys.stderr)
        return 1
    return 0
