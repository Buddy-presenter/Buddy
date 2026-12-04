# Operational monitoring for uploads and PDF analysis (#39)

For what Buddy costs and how long each step takes, measured end to end, see
[cost and latency](cost-and-latency.md).

## What is measured

The API and worker emit CloudWatch Embedded Metric Format (EMF) events into their existing
service log groups. `Buddy/Operational` contains:

| Signal | Source | Meaning |
| --- | --- | --- |
| UploadRequest | API | Count of successful (2xx), rejected (4xx), and failed (5xx) upload initialization/content-transfer responses. Redirects (3xx) are excluded as intermediate responses. |
| JobAttempt / JobOutcome | Worker | Claimed attempts and their success, retry, or dead-letter outcome. |
| DurationMs | API/worker | Upload request, complete job, metadata/manifest work, validation, and Bedrock call durations. |
| StageOutcome | Worker | Metadata inspection, manifest rendering, action validation, Bedrock call, and failure outcomes. |
| InputTokens / OutputTokens | Bedrock response via worker | Provider-reported token use for successful calls. Input usage includes document processing. |
| Queue age/backlog/DLQ | Native SQS metrics | Oldest visible message, visible queue depth, and dead-letter queue depth. |

The API also writes one `{"event":"api_request"}` line per HTTP request to its log group
within seconds: request ID, method, matched route template (`unmatched` otherwise),
status, duration and the client's first product token (for example `Python-urllib/3.14`).
It never records the URL, query string, identifiers, headers, tokens or client addresses.
Requests answered while staging is scaled to zero never reach the API; see the
load-balancer access logs in [infrastructure](infrastructure.md) for those.

Dimensions are restricted to environment, service, stage and outcome, with aggregate
dimension sets for service/outcome and service. Request, job, deck, source-revision and
analysis UUIDs, plus the analysis version number, are log properties only, never metric
dimensions. They support log correlation without creating high-cardinality metrics. The
events contain no raw file bytes, summaries, slide text,
provider response, tokens, email codes or filenames. Do not enable Bedrock model invocation
logging for this workload: the request contains the original private PDF.

The worker reports job-level elapsed time and provider-call elapsed time. The current
PDF metadata/render-manifest and action-validation routines do not expose independent
stable timing contracts, so their failures are associated with the job's safe stage and
outcome rather than claiming separate per-function latency metrics. Desktop rendering is
local and is not observed by these server metrics.

Provider token counts are the usage signal for analysis consumption. The dashboard also
plots AWS's account-wide `EstimatedCharges` billing metric in `us-east-1`. Billing metrics
must be enabled in the AWS account (CloudWatch billing alerts) and update several times
daily, so the graph can lag. If the metric is absent, use the existing AWS Budget alerts
while an account administrator enables billing metrics; do not infer zero spend from a
missing graph.
Actual AWS spend is also alerted through the existing account-wide gross-usage budget
(USD 100/month; actual-cost alerts above USD 25, 50, 75 and 100). That budget includes all
account services and is not a per-job or Bedrock-only cost report. Budgets can arrive after
usage, do not cap spending, and credits do not change gross usage. Use AWS Billing/Cost
Explorer for model/service cost attribution; do not infer dollar cost from tokens using an
undocumented or stale price.

## Dashboard and alert thresholds

The reviewed CloudFormation stack in `infra/cloudformation/staging-monitoring.yaml` owns
the staging `buddy-staging-operations` dashboard, SNS topic and alarms. Staging Terraform
explicitly disables these same resources so there is one owner and no name collision.
Production remains Terraform-managed. This split is deliberate: the AWS Terraform provider
download was rejected by the workstation's regional trade-controls endpoint, while AWS
CloudFormation manages these AWS-native resources without downloading that provider. The
stack takes the approved alert email as a deploy-time parameter; no email address is
committed to source control. The recipient must confirm the SNS subscription before email
delivery is active.

### Safe staging ownership handoff

Do the read-only preflight below before creating the CloudFormation stack or applying any
staging Terraform plan. Use the staging backend configuration and AWS account/region. The
expected result is no monitoring resource addresses in Terraform state and no matching
CloudWatch dashboard, alarms, or SNS topic in AWS. The staging state and account were
checked for this PR and contained none of these monitoring resources; consequently there
are no existing alarms or email subscription confirmations to transfer, and no Terraform
state removal is needed for the initial CloudFormation deployment.

```powershell
terraform -chdir=infra/terraform/environments/staging init -backend-config=backend.hcl
terraform -chdir=infra/terraform/environments/staging state list |
  Select-String 'aws_(cloudwatch_dashboard|cloudwatch_metric_alarm|sns_topic|sns_topic_policy|sns_topic_subscription)'

aws cloudwatch describe-alarms --alarm-name-prefix buddy-staging `
  --profile buddy-dev --region eu-central-1 `
  --query 'MetricAlarms[].AlarmName' --output json
aws cloudwatch list-dashboards --dashboard-name-prefix buddy-staging `
  --profile buddy-dev --region eu-central-1 `
  --query 'DashboardEntries[].DashboardName' --output json
aws sns list-topics --profile buddy-dev --region eu-central-1 `
  --query 'Topics[?contains(TopicArn, `buddy-staging-operations-alerts`)].TopicArn' --output json
```

All four checks must return no matching items before proceeding. If any Terraform address
or AWS resource is found, **stop**: do not apply the staging Terraform configuration with
monitoring disabled and do not create this stack. Terraform would otherwise plan to destroy
resources still in its state, while CloudFormation creation would collide with live names.
Keep the existing alarms, topic, policy and subscriptions in place and prepare a separate,
reviewed import/ownership-transfer plan for the exact resources found. Preserve any
confirmed SNS subscription and its endpoint; do not unsubscribe, delete, or recreate it as
part of a normal stack create. Verify CloudFormation import support and identifiers for
every resource before that separate migration, since a partial import is not a safe
handoff.

When the preflight is clean, no Terraform apply or state surgery is required to transfer
ownership: the state contains no monitoring addresses, and the reviewed staging config
keeps Terraform from creating them in future plans. Create a CloudFormation change set,
inspect it before execution, and require it to contain only additions for this stack. Then
execute it and verify the dashboard, five alarms, topic policy, and SNS subscription. The
new subscription starts pending and its owner must confirm it before email delivery works.
After deployment, confirm a Terraform plan still contains no monitoring-resource changes.

Validate the template before creating a change set:

```powershell
aws cloudformation validate-template `
  --template-body file://infra/cloudformation/staging-monitoring.yaml `
  --profile buddy-dev --region eu-central-1
```

For deployment, review the change set before executing it and pass the approved destination
from protected operator configuration. Do not put a recipient address in source control or
deployment logs. Verify the stack outputs, all five alarms, the dashboard and the confirmed
SNS subscription after deployment. The stack is CloudFormation-managed; do not import or
recreate its resources in the staging Terraform state.

Initial thresholds are intentionally conservative and based on the current worker limits:

| Alarm | Threshold | Operator meaning |
| --- | --- | --- |
| Queue age | Oldest message at least 300 seconds | Work is waiting longer than the normal retry backoff; check worker service health and recent logs. |
| Queue backlog | More than 10 visible messages for 10 minutes | Demand is outpacing the current single staging worker; check its health and error rate. |
| SQS dead-letter queue | At least one visible message | Inspect the sanitized worker logs and queue metadata; do not purge the shared queue. |
| Durable worker dead letter | At least one job in a five-minute period | Check the opaque job ID and safe error/stage, then use the bounded owner retry only after resolving the cause. |
| Worker retry | At least one retry in a five-minute period | Inspect recent stage/provider errors; a transient failure may self-recover, but repeated retries can exhaust the three-attempt limit. |

The worker's configured maximum attempt deadline is 900 seconds; the 300-second queue-age
threshold detects stalled dispatch well before that deadline. The backlog threshold is a
staging starting point, not an autoscaling target. Review these limits against measured
staging traffic after #24 deploys the worker. The AWS account budget remains the spending
alert; there is no hard spend cap.

## Triage and recovery

1. Open the environment's CloudWatch dashboard and identify whether the signal is queue
   delay, a retry, a durable dead letter, an API rejection, or provider latency/usage.
2. Search only the relevant API/worker log group and a narrow UTC time range. Use opaque
   request/job/deck UUIDs to correlate events. Never export document contents or broaden
   log access to the private file bucket.
3. For queue growth or age, check the ECS worker service's desired/running task count,
   deployment health, recent sanitized worker logs, and API outbox activity. If the worker
   is absent or unhealthy, pause further upload/analysis testing and restore a healthy
   worker deployment before retrying.
4. For a worker retry/dead letter, inspect the stable error code and stage, confirm queue,
   database, storage and provider availability, and fix the cause first. The owner can
   retry a durable failed job only within the existing lifetime attempt budget. Do not
   manually delete the durable job or purge SQS to silence an alarm.
5. For provider latency or rising usage, stop submitting test PDFs, inspect Bedrock
   service health and AWS actual-cost alerts, then resume only after the cause and expected
   spend are understood. Do not enable Bedrock request/response logging.
6. Confirm recovery by observing queue age/backlog fall, healthy worker tasks and no new
   retries/dead letters. CloudWatch sends an OK notification when an alarm returns to
   normal; document the UTC interval and safe identifiers without attaching source content.

## Acceptance status and cost

Automated tests validate EMF dimensions, correlation-ID restrictions and rejection of
unsafe values. The CloudFormation template and Terraform boundary checks validate resource
definitions, but they do not prove that SNS emails arrive. Per the agreed #39 then #24
sequence, deploy the reviewed API/worker, run the controlled worker failure, verify SNS
delivery, and confirm recovery **after #24 deploys the API and worker**. Keep live staging
acceptance pending until the deployment and delivery test are recorded.

EMF log ingestion, custom metric storage, dashboards, alarms and SNS delivery incur AWS
charges. EMF emits a small number of metrics for each bounded dimension set; identifiers
are excluded to prevent per-request metric creation. Review CloudWatch billing after the
staging test window and before increasing retention or adding new metric dimensions.

## Live presenting monitoring (#263)

The sections above cover uploads and analysis. This section covers the live presenting
path: decisions, speech, web search and slide images.

### Where to look

| What | Where | Needs |
|---|---|---|
| **Everything on one page** | Grafana dashboard "Buddy — home", published from `infra/grafana/buddy-home.json` on every merge (see [Team access](#team-access)) | A Grafana Cloud stack with CloudWatch, Sentry and Infinity (Langfuse) data sources |
| Cost: spend per provider, per presentation, per slide action | Grafana "Cost and the time you feel" row; CloudWatch dashboard spend widget | Metrics namespace `Buddy/Cost` (see [Cost and end-to-end latency](#cost-and-end-to-end-latency)) |
| The time you feel: words to slide change, Buddy Mini vs window | Grafana end-to-end panels; CloudWatch dashboard end-to-end widget | Desktop builds from #296 on, signed in to a saved session |
| Upload and analysis: uploads, job outcomes, time per stage, Bedrock tokens, cost per deck, queue backlog | Grafana "Upload, analysis and visual QA" row | `Buddy/Operational` (below) and `Buddy/Cost` `bedrock` |
| Visual QA: judgements and checks by result, judge and check time, cost per check | Grafana "Upload, analysis and visual QA" row; alarm `visual-qa-unavailable` | `Buddy/Operational` stages `visual_judgement`, `visual_check`; `Buddy/Cost` `bedrock_visual_qa` |
| Logs: API and worker errors, slowest API routes | Grafana log panels (CloudWatch Logs Insights) | The CloudWatch data source can read `/buddy/<environment>/api` and `/worker` |
| Live metrics, alarms and recent problems | CloudWatch dashboard **`buddy-staging-live`** (AWS console → CloudWatch → Dashboards) | AWS console access |
| Alarm emails | SNS topic `buddy-staging-live-alerts` | The recipient must confirm the subscription email |
| Errors with stack traces (API, worker, desktop) | Sentry | `BUDDY_SENTRY_DSN` on the API/worker tasks and in the desktop deployment file |
| One decision in detail (outcome, confidence, phase timings, model) | Langfuse | `BUDDY_LANGFUSE_PUBLIC_KEY` / `BUDDY_LANGFUSE_SECRET_KEY` (optional `BUDDY_LANGFUSE_HOST`) on the API |
| One decision end to end, with what the player showed | `scripts/decision_trace.py` ([decision traces](decision-traces.md)) | The desktop log, the API log and Langfuse keys in the environment |
| Nightly AI quality | GitHub Actions → "Quality canary", plus the dashboard's canary panel | Repository secret `TYPESAFE_API_KEY`; optional variable `BUDDY_CANARY_ROLE_ARN` (an AWS role allowed `cloudwatch:PutMetricData`) to publish scores |

### What is measured

- **Metrics:** the API writes content-free CloudWatch EMF metrics to the namespace
  `Buddy/Live`, with dimensions `Environment`, `Feature` and `Outcome`.
  - **Decisions:** one count per decision, labelled with an outcome: `action`, `stay`,
    `search`, `panel`, or a failure reason (`paced`, `deadline`, `provider_unavailable`,
    `rate_limited`, `candidates_unavailable`, …). Also the server time and time per phase:
    `Phase_session_Ms`, `Phase_quota_reservation_Ms`, `Phase_selection_Ms` (Jev) and
    `Phase_validation_Ms`.
  - **Speech:** one count per stream with its final status (`closed`, `connection_lost`,
    `provider_unavailable`, …) and its duration.
  - **Web search:** each search's outcome and duration.
  - **Slide images:** `stored`, `rejected` or `session_ended`.
  - **Quality canary:** `QualityAccuracy`, `QualityFalseActionRate` and `QualityErrors` for
    each sentence set.
- **Labels:** outcome labels are a fixed allowlist, and unknown codes become `other`. No
  speech, slide text, identifiers or provider messages appear in metrics, Sentry events or
  Langfuse traces.

### Alarms (email via `buddy-staging-live-alerts`)

| Alarm | Fires when | First check |
|---|---|---|
| `live-decision-failures` | Over 20% of at least 10 decisions failed in 10 minutes | Dashboard table "Latest decision problems": `provider_unavailable`/`deadline` point to Jev, `candidates_unavailable` to saved analyses |
| `live-decision-paced` | 10 or more decisions were refused by Buddy's rate limit in 5 minutes | Raise `BUDDY_AGENT_REQUESTS_PER_MINUTE` if usage grew |
| `live-decision-latency` | Server decision time p90 stays above 1.5 s for 15 minutes | The "Where decision time goes" panel |
| `live-speech-failures` | 3 or more failed speech streams in 10 minutes | The Deepgram key and Deepgram's status |
| `live-search-failures` | 3 or more failed web searches in 15 minutes | `search_unavailable` is DuckDuckGo; `answer_unavailable`/`rate_limited` is the Cohere key or plan |
| `live-api-5xx` | 5 or more server errors in 5 minutes | Sentry for the stack trace |
| `live-end-to-end-model` | Words to slide change for Jev decisions above 3 s at p90 for 15 minutes | If server decision time is fast, the delay is speech recognition, the network or the desktop |
| `live-end-to-end-local` | Words to slide change for instant (on-laptop) commands above 1 s at p90 for 15 minutes | Speech finals and the desktop's drawing time; these never wait for a model |
| `visual-qa-unavailable` | Claude could not judge 3 or more visual QA screenshot pairs in 30 minutes | Bedrock access and quotas for the visual model; Sentry |
| `daily-cost` | Estimated provider spend passed `DailyCostLimitUsd` (default USD 5) in a day | The spend-by-provider panel; provider bills are authoritative |

### Deploying the stack

The stack is `infra/cloudformation/staging-live-monitoring.yaml`, deployed as its own
CloudFormation stack, `buddy-staging-live-monitoring`. It is separate from the
upload/analysis stack, and deleting it removes only live monitoring.

```powershell
aws cloudformation deploy --stack-name buddy-staging-live-monitoring `
  --template-file infra/cloudformation/staging-live-monitoring.yaml `
  --parameter-overrides AlertEmail=<address> LoadBalancer=app/buddy-staging/<id> `
    TargetGroup=targetgroup/buddy-staging/<id> `
  --profile buddy-staging-tools --region eu-central-1
```

### Cost and end-to-end latency

**Cost (#296).** Every paid provider call writes one content-free event to the `Buddy/Cost`
namespace, labelled only with the provider: `jev` (live decisions), `cohere_chat` (web search
queries and answers, Cohere decisions), `cohere_embed` (slide retrieval), `deepgram` (speech:
audio seconds while the provider stream is open) and `bedrock` (deck analysis). Each carries
`Calls`, `InputTokens`, `OutputTokens`, `AudioSeconds` and `CostMicroUsd`, an estimate at list
prices from `backend/src/buddy_api/pricing.py` (each price is dated and sourced; update the
number, date and source together). Divide `CostMicroUsd` by 1,000,000 for USD. Presentations
started or resumed are counted as `Buddy/Live` `Feature=session`, `Outcome=started`, so the
dashboard shows cost per presentation and per slide action (`Outcome=action`). These are
estimates: promotions, credits and tiers change the real bill. AWS's own spend stays in the
`EstimatedCharges` panel and the AWS Budget alerts.

**Visual QA (#302).** Each time Claude judges a before/after screenshot pair (PDF visual QA on
the server, and PowerPoint checks captured on the presenter's PC), the API writes
`Buddy/Operational` `Service=api`, `Stage=visual_judgement` with `Outcome=success` (the action
works), `rejected` or `failed` (the judge was unavailable), plus the judgement's `DurationMs`.
Each finished desktop check (up to three judged attempts) writes `Stage=visual_check` with its
result and the time from its start to the published result. The judge's tokens and estimated
cost go to `Buddy/Cost` as `bedrock_visual_qa`, separate from deck analysis (`bedrock`).

**End-to-end latency (#296).** The desktop measures each slide action from the end of the
presenter's words to the slide changing on screen, and sends the numbers every 15 seconds to
`POST /api/v1/sessions/{id}/timings` (owner only). Each sample is a duration plus two fixed
labels: `local` (decided on the laptop) or `model` (decided by Jev), and `window` or `mini`
(Buddy Mini). They become `Buddy/Live` `Feature=end_to_end` with
`Outcome=local_window|local_mini|model_window|model_mini`. No words, slide text or other
identifiers are sent. The desktop log keeps the same numbers as `event=action_drawn`.

### Team access

The team uses one Grafana Cloud stack; nobody imports dashboards by hand.

**Direct dashboard:** [Buddy — home](https://buddypresenter.grafana.net/d/buddy-home?var-environment=staging).
The stack address is `https://buddypresenter.grafana.net`.

**Team viewer account:** `buddygrafana@gmail.com` (Viewer role). Obtain its password
through the team's private credential-sharing channel; passwords and verification codes
are not stored in this repository.

1. **Open it:** use the direct dashboard link above and sign in with the team's authorized
   Grafana viewer account (`buddygrafana@gmail.com`) or your own invited account. This is a
   Grafana sign-in, not your Buddy app sign-in. After authentication, reopen the direct link if necessary and select
   **staging**. Bookmark that dashboard.
   If your browser keeps signing into another account, open the link in an Incognito/private
   window and sign in with the intended account there.
2. **Invite teammates:** a stack admin opens **Administration → Users and access → Users →
   Invite**, enters their email and gives them the **Viewer** role (Editor for people who
   change panels). The free tier covers a small team.
3. **Keep it in sync:** the **Grafana dashboards** workflow publishes `infra/grafana/*.json`
   when its dashboard, publishing script, or workflow files change on main, and on manual
   dispatch. Set these once in GitHub → Settings → Secrets and variables →
   Actions: variable `GRAFANA_URL` (the stack URL), secret `GRAFANA_TOKEN` (a Grafana
   service-account token with the Editor role), and variables `GRAFANA_DS_CLOUDWATCH`,
   `GRAFANA_DS_SENTRY`, `GRAFANA_DS_LANGFUSE` (each data source's UID, shown in its settings
   URL). Optional: `GRAFANA_SENTRY_URL`, `GRAFANA_LANGFUSE_URL`, `GRAFANA_FOLDER_UID`. Run
   the workflow from the Actions tab once to publish immediately. Without the URL and token
   it skips and changes nothing.
4. **Change a panel:** edit `infra/grafana/buddy-home.json` in a PR (export the panel JSON
   from Grafana if you designed it there). Changes made only in Grafana are replaced by the
   next publish.

### Grafana setup (one-time)

1. Create a free Grafana Cloud stack, or an Amazon Managed Grafana workspace.
2. Add three data sources:
   - **CloudWatch:** a read-only AWS identity in eu-central-1, with us-east-1 for billing.
   - **Sentry:** the "Sentry" plugin, with an internal integration token that has read
     access to issues.
   - **Infinity:** for Langfuse, with base URL `https://cloud.langfuse.com` and basic
     authentication using the Langfuse public key and secret key.
3. Set the GitHub variables and secret in [Team access](#team-access) and run the
   **Grafana dashboards** workflow. (Importing `infra/grafana/buddy-home.json` by hand also
   works, but the next publish replaces it.)
4. The CloudWatch data source's identity also needs `logs:StartQuery`, `logs:GetQueryResults`
   and `logs:DescribeLogGroups` on `/buddy/<environment>/*` for the log panels.
