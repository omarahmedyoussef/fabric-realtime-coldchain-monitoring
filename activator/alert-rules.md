# Activator alert rules

Activator watches the KQL database and acts when a condition is met. Two rules cover the operational risks.

| Rule | Source | Condition | Action | Who |
| --- | --- | --- | --- | --- |
| Cold-chain excursion | KQL query `AlertsToRaise(ago(30m), now()) \| where alert_type == 'cold_chain_excursion'`, every 1 min | New `alert_id` appears | Teams message + email; `critical` also pages the on-call pharmacist | Dispatcher, pharmacist of the vendor |
| Late delivery | KQL query `AlertsToRaise(ago(30m), now()) \| where alert_type == 'late_delivery'`, every 5 min | New `alert_id` appears | Teams message to the city dispatch channel | City dispatcher |

Each alert carries a stable `alert_id`, so an alert that is still true on the next poll is not sent twice. Activator tracks the object by `alert_id`.

## Teams message template

```
🧊 Cold-chain {severity}: order {order_id}
{message}
Device {device_id} · pharmacy {vendor_id} · {city}
Action: call the courier, check the box, decide replace / continue per SOP-CC-04.
```

## Setup in Fabric

1. In `KQL_ColdChain`, open a KQL queryset and run the rule query.
2. Choose **Set alert**, run the query every 1 minute, and set the condition to "On each event" grouped by `alert_id`.
3. Add the action: a Teams message to the dispatch channel, using the template above.
4. Repeat for late deliveries.
