import argparse
import asyncio
import os
import sqlite3
import subprocess
import sys
from collections import defaultdict
from typing import cast, Any, Dict, List, Optional

from alt_commits.alt_lib import (
    check_ignored_up_to_date,
    load_ignored_shas,
    resolve_db_path,
    resolve_repo_path,
    save_ignored_shas,
)

# Try importing Textual for interactive TUI mode
try:
    from textual import on, work  # type: ignore[import-not-found,import-untyped,unused-ignore]
    from textual.app import App, ComposeResult  # type: ignore[import-not-found,import-untyped,unused-ignore]
    from textual.containers import Horizontal, ScrollableContainer, Vertical  # type: ignore[import-not-found,import-untyped,unused-ignore]
    from textual.screen import ModalScreen  # type: ignore[import-not-found,import-untyped,unused-ignore]
    from textual.widgets import Footer, Header, Input, Label, OptionList, Static  # type: ignore[import-not-found,import-untyped,unused-ignore]
    from textual.widgets.option_list import Option  # type: ignore[import-not-found,import-untyped,unused-ignore]
    HAS_TEXTUAL = True
except ImportError:
    HAS_TEXTUAL = False

DETECTION_NAMES = {
    1: "CHERRY_PICK_TAG",
    2: "SUBJECT_AND_DIFF",
    3: "SUBJECT_AND_TIMESTAMP",
}


class CANCEL:
    pass


def resolve_target_shas(conn: sqlite3.Connection, target: str) -> List[str]:
    """Resolves a Group ID (e.g. 'g1042') or SHA / SHA prefix to a list of SHAs in DB."""
    clean = target.strip().lower()
    cur = conn.cursor()

    if clean.startswith("g") and clean[1:].isdigit():
        gid = int(clean[1:])
        cur.execute("SELECT lower(hex(hash_value)) FROM hashes WHERE group_id = ?", (gid,))
        return [r[0] for r in cur.fetchall()]

    if len(clean) == 40 and all(c in "0123456789abcdef" for c in clean):
        return [clean]

    cur.execute("SELECT lower(hex(hash_value)) FROM hashes WHERE hex(hash_value) LIKE ?", (clean.upper() + "%",))
    return [r[0] for r in cur.fetchall()]


def run_cli_mode(args: argparse.Namespace, db_path: str) -> int:
    """CLI fallback mode when Textual is missing or --ignore/--unignore flags are passed."""
    ignored_shas, ignored_path = load_ignored_shas(args.ignored)

    if args.list_ignored:
        print(f"Ignored SHAs ({len(ignored_shas)} total) [{ignored_path}]:")
        for sha in sorted(ignored_shas):
            print(f"  {sha}")
        return 0

    has_actions = bool(args.ignore or args.unignore)

    if not has_actions:
        if not HAS_TEXTUAL:
            print("Notice: 'textual' Python module is not installed. TUI browser mode is unavailable.", file=sys.stderr)
            print("Install textual via 'pip install textual' for full TUI support.\n", file=sys.stderr)
            print("Command-line ignore options:", file=sys.stderr)
            print("  alt-browser -i e4e9b9248ff       # Ignore a commit SHA", file=sys.stderr)
            print("  alt-browser -i g1042             # Ignore an entire Group ID", file=sys.stderr)
            print("  alt-browser -u g1042             # Unignore a Group ID", file=sys.stderr)
            print("  alt-browser --list-ignored       # List currently ignored SHAs", file=sys.stderr)
            return 1
        return 0

    if not os.path.exists(db_path):
        sys.stderr.write(f"Error: Database file '{db_path}' not found.\n")
        return 1

    conn = sqlite3.connect(db_path)
    modified = False

    if args.ignore:
        for item in args.ignore:
            shas = resolve_target_shas(conn, item)
            if not shas:
                print(f"Warning: No matching commits found in DB for target '{item}'.", file=sys.stderr)
            else:
                for sha in shas:
                    ignored_shas.add(sha)
                print(f"Ignored {len(shas)} commit(s) for '{item}'.")
                modified = True

    if args.unignore:
        for item in args.unignore:
            shas = resolve_target_shas(conn, item)
            if not shas:
                print(f"Warning: No matching commits found in DB for target '{item}'.", file=sys.stderr)
            else:
                for sha in shas:
                    ignored_shas.discard(sha)
                print(f"Unignored {len(shas)} commit(s) for '{item}'.")
                modified = True

    conn.close()

    if modified:
        save_ignored_shas(ignored_path, ignored_shas)
        print(f"Saved updated ignore list to '{ignored_path}'.")

    return 0


if HAS_TEXTUAL:
    class FilterModal(ModalScreen[int | type[CANCEL]]):  # type: ignore[misc,unused-ignore]
        BINDINGS = [("escape", "cancel", "Cancel")]

        CSS = """
        FilterModal {
            align: center middle;
            background: rgba(0, 0, 0, 0.6);
        }

        #filter-dialog {
            width: 45;
            height: 12;
            border: heavy $accent;
            background: $panel;
        }

        #filter-title {
            background: $accent;
            color: $text;
            text-align: center;
            text-style: bold;
            width: 100%;
            padding: 0 1;
        }

        #filter-options {
            height: 100%;
            border: none;
        }
        """

        def __init__(self, current_selection: Optional[int] = None):
            super().__init__()
            self.current_selection = current_selection

        def compose(self) -> ComposeResult:
            with Vertical(id="filter-dialog"):
                yield Label("Filter by Detection Type", id="filter-title")
                yield OptionList(id="filter-options")

        def on_mount(self) -> None:
            option_list = self.query_one("#filter-options", OptionList)
            option_list.add_option(Option("All Detection Types", id="all"))

            highlight_idx = 0
            idx = 1
            for dt_id, dt_name in DETECTION_NAMES.items():
                option_list.add_option(Option(dt_name, id=str(dt_id)))
                if dt_id == self.current_selection:
                    highlight_idx = idx
                idx += 1

            option_list.highlighted = highlight_idx
            option_list.focus()

        def action_cancel(self) -> None:
            self.dismiss(CANCEL)

        @on(OptionList.OptionSelected, "#filter-options")  # type: ignore[misc,unused-ignore,untyped-decorator]
        def on_option_selected(self, event: OptionList.OptionSelected) -> None:
            if event.option.id == "all" or event.option.id is None:
                self.dismiss(None)
            else:
                self.dismiss(int(event.option.id))


    class SearchModal(ModalScreen[str | type[CANCEL]]):  # type: ignore[misc,unused-ignore]
        BINDINGS = [("escape", "cancel", "Cancel")]

        CSS = """
        SearchModal {
            align: center middle;
            background: rgba(0, 0, 0, 0.6);
        }

        #search-dialog {
            width: 50;
            height: 9;
            border: heavy $accent;
            background: $panel;
        }

        #search-title {
            background: $accent;
            color: $text;
            text-align: center;
            text-style: bold;
            width: 100%;
            padding: 0 1;
        }

        #search-input {
            margin: 1 2;
        }
        """

        def compose(self) -> ComposeResult:
            with Vertical(id="search-dialog"):
                yield Label("Search Commit Hash", id="search-title")
                yield Input(placeholder="Enter SHA (full or partial)...", id="search-input")

        def on_mount(self) -> None:
            self.query_one("#search-input", Input).focus()

        def action_cancel(self) -> None:
            self.dismiss(CANCEL)

        @on(Input.Submitted, "#search-input")  # type: ignore[misc,unused-ignore,untyped-decorator]
        def on_input_submitted(self, event: Input.Submitted) -> None:
            val = event.value.strip()
            if val:
                self.dismiss(val)
            else:
                self.dismiss(CANCEL)


    class MessageSearchModal(ModalScreen[str | type[CANCEL]]):  # type: ignore[misc,unused-ignore]
        BINDINGS = [("escape", "cancel", "Cancel")]

        CSS = """
        MessageSearchModal {
            align: center middle;
            background: rgba(0, 0, 0, 0.6);
        }

        #msg-search-dialog {
            width: 50;
            height: 9;
            border: heavy $accent;
            background: $panel;
        }

        #msg-search-title {
            background: $accent;
            color: $text;
            text-align: center;
            text-style: bold;
            width: 100%;
            padding: 0 1;
        }

        #msg-search-input {
            margin: 1 2;
        }
        """

        def compose(self) -> ComposeResult:
            with Vertical(id="msg-search-dialog"):
                yield Label("Search Commit Message", id="msg-search-title")
                yield Input(
                    placeholder="Enter search text (leave blank to clear)...",
                    id="msg-search-input",
                )

        def on_mount(self) -> None:
            self.query_one("#msg-search-input", Input).focus()

        def action_cancel(self) -> None:
            self.dismiss(CANCEL)

        @on(Input.Submitted, "#msg-search-input")  # type: ignore[misc,unused-ignore,untyped-decorator]
        def on_input_submitted(self, event: Input.Submitted) -> None:
            val = event.value.strip()
            self.dismiss(val)


    class CommitBrowserApp(App[int | type[CANCEL]]):  # type: ignore[misc,unused-ignore]
        CSS = """
        Screen {
            layout: horizontal;
        }

        #groups-container {
            width: 25%;
            height: 100%;
            border-right: heavy $accent;
        }

        #shas-container {
            width: 30%;
            height: 100%;
            border-right: heavy $accent;
        }

        #commit-container {
            width: 45%;
            height: 100%;
        }

        .panel-title {
            background: $accent;
            color: $text;
            text-align: center;
            text-style: bold;
            width: 100%;
            padding: 0 1;
        }

        OptionList {
            height: 100%;
            border: none;
        }

        #commit-view {
            padding: 1;
        }
        """

        BINDINGS = [
            ("q", "quit", "Quit"),
            ("f", "filter", "Filter"),
            ("s", "search", "Search SHA"),
            ("m", "search_message", "Search Msg"),
            ("i", "toggle_ignored", "Ignore/Unignore"),
            ("I", "toggle_show_ignored", "Show/Hide Ignored"),
            ("tab", "focus_next", "Focus Next Pane"),
            ("shift+tab", "focus_previous", "Focus Prev Pane"),
        ]

        def __init__(self, repo_path: str, db_path: str, ignored_param: Optional[str] = None):
            super().__init__()
            self.repo_path = os.path.abspath(os.path.expanduser(repo_path))
            self.db_path = db_path
            self.ignored_param = ignored_param
            self.ignored_shas, self.ignored_path = load_ignored_shas(ignored_param)
            self.conn: Optional[sqlite3.Connection] = None
            self.group_ids: List[int] = []
            self.current_shas: List[str] = []
            self.sha_dt_map: Dict[str, str] = {}
            self.selected_detection_type: Optional[int] = None
            self.target_sha_to_select: Optional[str] = None
            self.show_ignored: bool = True
            self.search_msg_query: Optional[str] = None

        def compose(self) -> ComposeResult:
            yield Header()
            with Horizontal():
                with Vertical(id="groups-container"):
                    yield Label("Group Section (All)", id="groups-title", classes="panel-title")
                    yield OptionList(id="groups-list")
                with Vertical(id="shas-container"):
                    yield Label("SHA Section", classes="panel-title")
                    yield OptionList(id="shas-list")
                with Vertical(id="commit-container"):
                    yield Label("Commit Content", classes="panel-title")
                    with ScrollableContainer():
                        yield Static(id="commit-view", expand=True, markup=False)
            yield Footer()

        def load_ignored(self) -> None:
            try:
                self.ignored_shas, self.ignored_path = load_ignored_shas(self.ignored_param)
            except Exception as e:
                self.notify(f"Failed to load ignored list: {e}", severity="error")

        def save_ignored(self) -> None:
            save_ignored_shas(self.ignored_path, self.ignored_shas)

        def on_mount(self) -> None:
            if not os.path.exists(self.repo_path):
                self.exit(message=f"Error: Repository path '{self.repo_path}' does not exist.")
                return

            if not os.path.exists(self.db_path):
                self.exit(message=f"Error: Database file '{self.db_path}' does not exist.")
                return

            self.conn = sqlite3.connect(self.db_path)
            self.conn.execute("PRAGMA busy_timeout = 5000;")
            self.load_ignored()
            self.update_group_title()
            self.load_groups()

        def action_toggle_show_ignored(self) -> None:
            self.show_ignored = not self.show_ignored
            status = "showing" if self.show_ignored else "hiding"
            self.notify(f"Now {status} ignored items", severity="information")
            self.update_group_title()

            groups_list = self.query_one("#groups-list", OptionList)
            current_gid = (
                self.group_ids[groups_list.highlighted]
                if groups_list.highlighted is not None
                and 0 <= groups_list.highlighted < len(self.group_ids)
                else None
            )
            self.load_groups(target_gid=current_gid)

        def action_toggle_ignored(self) -> None:
            focused = self.focused
            if not focused or not self.conn:
                return

            if focused.id == "groups-list":
                groups_list = self.query_one("#groups-list", OptionList)
                if (
                    groups_list.highlighted is not None
                    and 0 <= groups_list.highlighted < len(self.group_ids)
                ):
                    gid = self.group_ids[groups_list.highlighted]
                    cur = self.conn.cursor()
                    cur.execute(
                        "SELECT lower(hex(hash_value)) FROM hashes WHERE group_id = ?",
                        (gid,),
                    )
                    shas_in_group = [r[0] for r in cur.fetchall()]

                    all_ignored = all(sha in self.ignored_shas for sha in shas_in_group)
                    if all_ignored:
                        self.ignored_shas.difference_update(shas_in_group)
                        self.notify(f"Unignored Group #{gid}", severity="information")
                    else:
                        self.ignored_shas.update(shas_in_group)
                        self.notify(f"Ignored Group #{gid}", severity="information")

                    self.save_ignored()
                    self.load_groups(target_gid=gid)

            elif focused.id == "shas-list":
                shas_list = self.query_one("#shas-list", OptionList)
                if (
                    shas_list.highlighted is not None
                    and 0 <= shas_list.highlighted < len(self.current_shas)
                ):
                    sha = self.current_shas[shas_list.highlighted]
                    if sha in self.ignored_shas:
                        self.ignored_shas.remove(sha)
                        self.notify(f"Unignored SHA {sha[:10]}", severity="information")
                    else:
                        self.ignored_shas.add(sha)
                        self.notify(f"Ignored SHA {sha[:10]}", severity="information")

                    self.save_ignored()

                    groups_list = self.query_one("#groups-list", OptionList)
                    current_gid = (
                        self.group_ids[groups_list.highlighted]
                        if groups_list.highlighted is not None
                        and 0 <= groups_list.highlighted < len(self.group_ids)
                        else None
                    )
                    self.target_sha_to_select = sha
                    self.load_groups(target_gid=current_gid)
                    self.query_one("#shas-list", OptionList).focus()

        def action_filter(self) -> None:
            def apply_filter(result: Optional[int] | type[CANCEL]) ->None:
                if result is CANCEL:
                    return
                # mypy does not correctly do type narrowing based on is CANCEL
                result = cast(Optional[int], result)
                self.selected_detection_type = result
                self.update_group_title()
                self.load_groups()

            self.push_screen(FilterModal(self.selected_detection_type), apply_filter)

        def action_search(self) -> None:
            def perform_search(sha_query: Optional[str] | type[CANCEL]) -> None:
                if sha_query is CANCEL or not sha_query or not self.conn:
                    return
                sha_query = cast(str, sha_query)

                cur = self.conn.cursor()
                cur.execute(
                    "SELECT group_id, lower(hex(hash_value)) FROM hashes WHERE lower(hex(hash_value)) LIKE ?",
                    (f"{sha_query.lower()}%",),
                )
                rows = cur.fetchall()

                match = None
                for row in rows:
                    if self.show_ignored or row[1] not in self.ignored_shas:
                        match = row
                        break

                if not match:
                    self.notify(f"No matching SHA '{sha_query}' found.", severity="warning")
                    return

                target_gid, target_sha = match

                self.selected_detection_type = None
                self.update_group_title()

                self.target_sha_to_select = target_sha
                self.load_groups(target_gid=target_gid)

                self.query_one("#shas-list", OptionList).focus()

            self.push_screen(SearchModal(), perform_search)

        def action_search_message(self) -> None:
            def perform_msg_search(query: Optional[str] | type[CANCEL]) -> None:
                if query is CANCEL or not self.conn:
                    return
                query = cast(Optional[str], query)

                cur = self.conn.cursor()
                cur.execute(
                    "CREATE TEMP TABLE IF NOT EXISTS temp_msg_matches (sha TEXT PRIMARY KEY)"
                )
                cur.execute("DELETE FROM temp_msg_matches")

                if not query:
                    self.search_msg_query = None
                    self.update_group_title()
                    self.load_groups()
                    self.notify("Message search filter cleared.", severity="information")
                    return

                try:
                    res = subprocess.run(
                        ["git", "log", "--all", f"--grep={query}", "-i", "--format=%H"],
                        cwd=self.repo_path,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        universal_newlines=True,
                        errors="replace",
                        timeout=15,
                    )
                    if res.returncode != 0:
                        self.notify(f"Git log search failed: {res.stderr}", severity="error")
                        return
                except Exception as e:
                    self.notify(f"Failed to execute git log: {e}", severity="error")
                    return

                matching_shas = [
                    line.strip().lower()
                    for line in res.stdout.splitlines()
                    if line.strip()
                ]

                if not matching_shas:
                    self.notify(
                        f"No commit messages matching '{query}' found.", severity="warning"
                    )
                    self.search_msg_query = None
                    self.update_group_title()
                    self.load_groups()
                    return

                cur.executemany(
                    "INSERT OR IGNORE INTO temp_msg_matches VALUES (?)",
                    [(s,) for s in matching_shas],
                )

                cur.execute(
                    "SELECT COUNT(DISTINCT hash_value) FROM hashes WHERE lower(hex(hash_value)) IN (SELECT sha FROM temp_msg_matches)"
                )
                db_count = cur.fetchone()[0]

                self.search_msg_query = query
                self.update_group_title()
                self.load_groups()

                if db_count > 0:
                    self.notify(
                        f"Found {len(matching_shas)} matching commits ({db_count} in database).",
                        severity="information",
                    )
                else:
                    self.notify(
                        f"Found {len(matching_shas)} matching commits in repository, but none in database.",
                        severity="warning",
                    )

            self.push_screen(MessageSearchModal(), perform_msg_search)

        def update_group_title(self) -> None:
            title_label = self.query_one("#groups-title", Label)
            dt_str = (
                "All"
                if self.selected_detection_type is None
                else DETECTION_NAMES.get(self.selected_detection_type, "Filtered")
            )
            msg_str = f" [Msg: '{self.search_msg_query}']" if self.search_msg_query else ""
            ign_str = " [Show Ignored]" if self.show_ignored else ""
            title_label.update(f"Group Section ({dt_str}){msg_str}{ign_str}")

        def load_groups(self, target_gid: Optional[int] = None) -> None:
            if not self.conn:
                return

            where_conditions = []
            params: List[Any] = []

            if self.selected_detection_type is not None:
                where_conditions.append("detection_type = ?")
                params.append(self.selected_detection_type)

            if self.search_msg_query:
                where_conditions.append(
                    "lower(hex(hash_value)) IN (SELECT sha FROM temp_msg_matches)"
                )

            where_clause = " WHERE " + " AND ".join(where_conditions) if where_conditions else ""

            cur = self.conn.cursor()
            cur.execute(
                f"""
                SELECT group_id, lower(hex(hash_value))
                FROM hashes 
                {where_clause}
            """,
                params,
            )
            raw_rows = cur.fetchall()

            gid_to_shas: Dict[int, List[str]] = defaultdict(list)
            for gid, sha in raw_rows:
                gid_to_shas[gid].append(sha)

            group_items = []
            for gid, shas in gid_to_shas.items():
                ign_count = sum(1 for s in shas if s in self.ignored_shas)
                if not self.show_ignored:
                    active_count = len(shas) - ign_count
                    if active_count == 0:
                        continue
                    group_items.append((gid, active_count, ign_count, len(shas)))
                else:
                    group_items.append((gid, len(shas), ign_count, len(shas)))

            group_items.sort(key=lambda item: (-item[1], item[0]))

            groups_list = self.query_one("#groups-list", OptionList)
            groups_list.clear_options()
            self.group_ids = []

            for gid, count, ign_count, total_len in group_items:
                self.group_ids.append(gid)

                if self.show_ignored and self.ignored_shas:
                    if ign_count == total_len and total_len > 0:
                        label = f"[strike]Group #{gid} ({count} members)[/strike] \\[IGNORED]"
                    elif ign_count > 0:
                        label = f"Group #{gid} ({count} members) \\[{ign_count} IGN]"
                    else:
                        label = f"Group #{gid} ({count} members)"
                else:
                    label = f"Group #{gid} ({count} members)"

                groups_list.add_option(Option(label, id=str(gid)))

            if self.group_ids:
                gid_idx = (
                    self.group_ids.index(target_gid)
                    if target_gid is not None and target_gid in self.group_ids
                    else 0
                )
                groups_list.highlighted = gid_idx
                self.load_shas_for_group(self.group_ids[gid_idx])
            else:
                self.current_shas = []
                self.sha_dt_map = {}
                shas_list = self.query_one("#shas-list", OptionList)
                shas_list.clear_options()
                self.query_one("#commit-view", Static).update("")

        def load_shas_for_group(self, group_id: int) -> None:
            if not self.conn:
                return
            cur = self.conn.cursor()

            where_conditions = ["group_id = ?"]
            params: List[Any] = [group_id]

            if self.selected_detection_type is not None:
                where_conditions.append("detection_type = ?")
                params.append(self.selected_detection_type)

            if self.search_msg_query:
                where_conditions.append(
                    "lower(hex(hash_value)) IN (SELECT sha FROM temp_msg_matches)"
                )

            where_clause = " WHERE " + " AND ".join(where_conditions)

            cur.execute(
                f"""
                SELECT lower(hex(hash_value)), detection_type 
                FROM hashes 
                {where_clause}
            """,
                params,
            )
            rows = cur.fetchall()

            shas_list = self.query_one("#shas-list", OptionList)
            shas_list.clear_options()
            self.current_shas = []
            self.sha_dt_map = {}

            for sha, dt in rows:
                if not self.show_ignored and sha in self.ignored_shas:
                    continue
                self.current_shas.append(sha)
                dt_str = DETECTION_NAMES.get(dt, f"TYPE_{dt}")
                self.sha_dt_map[sha] = dt_str

                if sha in self.ignored_shas:
                    label = f"[strike]{sha[:10]}[/strike] \\[{dt_str}] \\[IGNORED]"
                else:
                    label = f"{sha[:10]} \\[{dt_str}]"

                shas_list.add_option(Option(label, id=sha))

            if self.current_shas:
                highlight_idx = 0
                if (
                    self.target_sha_to_select
                    and self.target_sha_to_select in self.current_shas
                ):
                    highlight_idx = self.current_shas.index(self.target_sha_to_select)
                else:
                    self.target_sha_to_select = None

                shas_list.highlighted = highlight_idx
                self.show_commit(self.current_shas[highlight_idx])
            else:
                self.query_one("#commit-view", Static).update("")

        @work(exclusive=True)  # type: ignore[misc,unused-ignore,untyped-decorator]
        async def show_commit(self, sha: str) -> None:
            dt_str = self.sha_dt_map.get(sha, "UNKNOWN")
            header = f"Detection Type: {dt_str}\n" + "-" * 50 + "\n\n"

            def _fetch_git_show() -> subprocess.CompletedProcess[str]:
                return subprocess.run(
                    ["git", "show", "--stat", "-p", sha],
                    cwd=self.repo_path,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    universal_newlines=True,
                    errors="replace",
                    timeout=30,
                )

            try:
                res = await asyncio.to_thread(_fetch_git_show)
                output = (
                    res.stdout
                    if res.returncode == 0
                    else f"Error running git show:\n{res.stderr}"
                )
            except Exception as e:
                output = f"Failed to execute git show: {e}"

            try:
                self.query_one("#commit-view", Static).update(header + output)
            except Exception:
                pass

        @on(OptionList.OptionHighlighted, "#groups-list")  # type: ignore[misc,unused-ignore,untyped-decorator]
        def on_group_highlighted(self, event: OptionList.OptionHighlighted) -> None:
            if event.option_index is not None and 0 <= event.option_index < len(
                self.group_ids
            ):
                gid = self.group_ids[event.option_index]
                self.load_shas_for_group(gid)

        @on(OptionList.OptionSelected, "#groups-list")  # type: ignore[misc,unused-ignore,untyped-decorator]
        def on_group_selected(self, _event: OptionList.OptionSelected) -> None:
            self.query_one("#shas-list", OptionList).focus()

        @on(OptionList.OptionHighlighted, "#shas-list")  # type: ignore[misc,unused-ignore,untyped-decorator]
        def on_sha_highlighted(self, event: OptionList.OptionHighlighted) -> None:
            if event.option_index is not None and 0 <= event.option_index < len(
                self.current_shas
            ):
                sha = self.current_shas[event.option_index]
                self.show_commit(sha)

        def on_unmount(self) -> None:
            if self.conn:
                self.conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Inspect git-together commit groups interactively or via CLI flags."
    )
    parser.add_argument(
        "repo_path",
        nargs="?",
        default=None,
        help="Path to the Linux kernel Git repository (defaults to $LINUX_GIT if set).",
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
        "-i",
        "--ignore",
        nargs="+",
        metavar="TARGET",
        help="Ignore commit SHA(s) or Group ID(s) (e.g. 'e4e9b9248ff' or 'g1042').",
    )
    parser.add_argument(
        "-u",
        "--unignore",
        nargs="+",
        metavar="TARGET",
        help="Unignore commit SHA(s) or Group ID(s) (e.g. 'e4e9b9248ff' or 'g1042').",
    )
    parser.add_argument(
        "--list-ignored",
        action="store_true",
        help="List all currently ignored SHAs.",
    )

    args = parser.parse_args()

    repo_path = resolve_repo_path(args.repo_path)

    # Pre-flight check: Run git fetch in kernel-source and verify local ignored file is up to date
    check_ignored_up_to_date(args.ignored)

    db_path = resolve_db_path(args.db)

    # Check if CLI action mode is requested or if Textual is missing
    if args.ignore or args.unignore or args.list_ignored or not HAS_TEXTUAL:
        return run_cli_mode(args, db_path)
    else:
        app = CommitBrowserApp(repo_path, db_path, args.ignored)
        app.run()

    return 0
