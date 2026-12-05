# Exporting your data

## Self-service export

Owners and admins can export from Settings > Data > Export. Choose the workspace and a format (JSON or CSV) and select "Request export". We email a download link when it is ready, usually within an hour. Links are valid for 7 days.

## What is included

Records, comments, file metadata and audit log entries for the workspace. Uploaded files are included as a separate archive. API keys and secrets are never exported.

## Limits

One export per workspace per 24 hours. Workspaces larger than 50 GB are exported in several archives.

## API

The `/v1/exports` endpoint creates and lists exports with the same options. It counts toward your API rate limit.

## Before leaving

Request an export before cancelling your plan or deleting your account. Data is not available for export once an account has been deleted.
