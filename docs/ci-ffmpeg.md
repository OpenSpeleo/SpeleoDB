# FFmpeg in CI

The backend CI job uses `.github/actions/setup-ffmpeg` after checkout to install
`ffmpeg` and `ffprobe` from Ubuntu's authenticated package repositories. This
follows the distribution-package approach used by `compose/Dockerfile`. CI uses
the package available for its Ubuntu runner, rather than a separate static
release channel.

The local composite action replaces
[FedericoCarboni/setup-ffmpeg](https://github.com/FedericoCarboni/setup-ffmpeg).
Its external static-build provider caused two setup failures: version discovery
could not parse the provider's README, and a subsequent direct archive download
completed with a response that XZ could not decode. Retrying only HTTP failures
does not address a successful HTTP response containing an unusable archive. The
action no longer contacts that provider. Its original MIT license remains beside
the local replacement.

The action supports the workflow's Ubuntu x86_64 runner with passwordless sudo.
APT refreshes package indexes with repository errors treated as failures, then
installs FFmpeg without recommended packages. Both commands use bounded network
timeouts and retry failed acquisitions. Normal APT signature and package
integrity verification remain enabled.

Both executables must report their versions before the action publishes its
outputs. The `ffmpeg-version` output comes from the executable; `ffmpeg-path`
identifies its directory. The action leaves PATH unchanged: `/usr/bin` is
already available, and prepending it would shadow the Python virtual environment
activated by setup-uv, causing later Django commands to use the system Python.
The action needs no JavaScript bundle, Node runtime, custom archive handling, or
persistent tool cache. Ubuntu's runner and package repository determine the
installed release and download cost.

Maintain this action with the backend workflow. Validate workflow YAML with
actionlint and yamllint, and shell syntax with Bash and ShellCheck. A successful
CI setup step verifies the real package installation and executables; the
existing backend media tests cover the application's use of them.
