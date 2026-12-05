# Outages and the status page

## Check status first

Live system status is published at status.acmecloud.example. You can subscribe to email, Slack or webhook notifications for the components you use. If the page shows an incident, support has the same information and will not be able to resolve it faster; follow the incident updates.

## Reporting a problem

If the status page is green but something is broken, open a ticket with the workspace name, the time the problem started (with time zone), and any request IDs from API error responses (the `X-Request-Id` header). This lets us find the failing requests quickly.

## After an incident

We publish a post-incident report within five business days for any incident that affected customers for more than 30 minutes.

## Credits

Pro and Enterprise customers are eligible for a service credit when monthly uptime falls below the target for their plan (99.9% for Pro, 99.95% for Enterprise). Credits are not paid out as cash refunds. Request one by contacting support within 30 days of the incident.
