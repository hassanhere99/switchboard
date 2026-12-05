# API rate limits

Limits are applied per workspace, per minute, and depend on your plan.

| Plan | Requests per minute |
|------|---------------------|
| Free | 60 |
| Pro | 600 |
| Enterprise | 3,000 |

## When you hit the limit

The API returns HTTP 429 with a `Retry-After` header giving the number of seconds to wait. Every response includes `X-RateLimit-Limit`, `X-RateLimit-Remaining` and `X-RateLimit-Reset` headers so you can slow down before being rejected.

## Staying under the limit

Retry 429 responses with exponential backoff and jitter. Batch reads with the `/v1/records:batchGet` endpoint, which counts as a single request for up to 100 records. Cache responses that change rarely.

## Higher limits

For a one-off spike, buy an API Burst Pack (10 million extra requests this month, $75). For sustained higher limits, contact sales about Enterprise.
