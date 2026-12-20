# Security

Report a vulnerability privately through the repository host's private vulnerability reporting (for GitHub: Security tab, "Report a vulnerability"), not in a public issue.

Never paste secrets, API keys, cookies, tokens, personal data or full command output containing them into an issue, pull request or report. Review local paths in `justro --json doctor` before sharing its output.

## Portal transport

The official portal serves the WSDL over HTTP. Its HTTPS WSDL returns 525.
The three scoped Semgrep exceptions cover robots.txt, WSDL and SOAP requests
to that endpoint. Query parameters and responses travel without transport
encryption. Use inputs appropriate for the public service.

Only the latest release is supported.
