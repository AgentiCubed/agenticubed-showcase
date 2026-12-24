# optimization-audit

A Mistral Studio workflow worker. The `optimization-audit` workflow audits a
GPU training-workload optimization pull request using the Halo/Nyamkhuu
field-guide methodology: it gathers the PR description, diff, changed files
and result artifacts from GitHub, produces a claim-by-claim audit report,
waits for human approval, and posts the approved report as a PR comment.

It runs on behalf of the user who starts it and uses their `github_app`
connector credential. It never posts anything unless the user approves the
draft in the conversation.

## Run

Start it in Studio or Vibe Work with input such as:

```json
{
  "request": {
    "owner": "AgentiCubed",
    "repo": "agenticubed-showcase",
    "pull_number": 1
  }
}
```

`base_ref` is optional; the audit defaults to the PR's base branch.

## Deploy

Managed deployment from this repository: set `build_directory` to
`optimization-audit` and `dockerfile_path` to `Dockerfile`. The worker needs
`mistralai-workflows` 3.10+; the service-account token is injected by the
platform, so no API key belongs in the image or the repository.
