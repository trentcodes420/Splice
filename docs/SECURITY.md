# Security

- The worker listens on `127.0.0.1` only. Any other host value exits.
- Routes require the launch token. File URLs repeat it as a query parameter because media elements cannot set headers. Do not expose the port off the machine.
- Reference URLs must be `https` on YouTube or Vimeo. Redirects are not followed. Other hosts, IP addresses, and credentials in the URL are rejected.
- Subprocesses are FFmpeg and FFprobe with argument lists. `shell=True` is not used. Model output is parsed as JSON and validated. It is not executed.
- Cache cleanup deletes files under that project's cache directory and refuses a path outside it.
- Original media is never deleted by the app. Relink updates the stored path and drops stale analysis.
- An audit log at `audit.log` in the data directory records project, import, edit, render, and approval events. It does not store the token.
- There is no telemetry and no embedded API credential.
