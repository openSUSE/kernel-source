## Coverage reports

There are two types of them:
  * inline coverage report displayed in respective MR's Gitlab diff viewer
    (thanks to the generated coverage.xml file),
  * complete coverage reports as HTML pages.
    * Those would be ideally viewable artifacts in Gitlab MR UI but Gitlab
      would only allow to _download_ these, so there is hacky `pages_coverage`
      job that collects those artifacts and publishes them on project's Gitlab
      pages.
    * [current address](https://kernel-source-scripts-e16d60.io.suse.de/)

## Local testing

You can user `./run-tests --images ...` to run the tests in same container
images as CI does but on your local machine (w/podman).
