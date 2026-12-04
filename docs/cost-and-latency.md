# Cost and latency of Buddy (#306)

Every cost and every wait in Buddy, from uploading a deck to presenting it, with averages per
deck, page, action, decision, minute and month. Numbers are **measured** on staging or in the
repository's evidence unless marked *estimated*. Prices are list prices; provider bills,
credits and promotions decide the real amount. Data was collected on 2026-12-03.

## At a glance

| What | Cost | Time |
| --- | --- | --- |
| **One PDF deck, uploaded and checked** (12 pages, ~60 actions) | **~$1.07** model cost: analysis $0.15 + visual QA $0.92 | Summaries ready in 40–80 s; all actions executed in 2–10 min; visual QA done in 7–33 min |
| Per PDF page | ~$0.09 | ~31–59 s of processing |
| Per PDF action (generated and visually checked) | ~$0.016 | ~5 s executed + ~5–10 s judged |
| **One PowerPoint deck** | Analysis *estimated* ~$0.05–0.15 (text only); each check attempt ~$0.016 | Each check attempt ~17–18 s on the presenter's PC |
| **One hour of presenting** | **~$0.57** (staging mix, measured counts); ~$0.96 if speaking non-stop; *estimated* up to $1.5–1.9 with today's settings | Instant commands ~0.2 s to the slide; model decisions ~1.1–1.2 s (p95 ~1.9 s) |
| Per live decision | ~$0.00017 (Jev) | Server 0.44 s p50, 1.13 s p95 |
| **AWS, fixed** | **~$63 / month** | — |
| AWS, running servers | ~$0.10 per hour awake; ~$15 / month with idle scaling | First request after sleeping waits for a task to start |
| **Monthly run rate (staging)** | **~$85–90** at current use (forecast for December: ~$115) | — |

Where the money goes per deck: **visual QA is ~86% of a PDF deck's model cost**. Per hour of
presenting, **speech recognition (Deepgram) is ~80%**. Per month, **fixed AWS infrastructure**
(load balancer, database, firewall, image storage) is the largest share.

## Services and prices

| Service | Used for | Price (list) | Checked |
| --- | --- | --- | --- |
| Amazon Bedrock, Claude Sonnet 4.6 (`eu.anthropic.claude-sonnet-4-6`, EU profile) | Deck analysis (PDF and PowerPoint); visual QA judgements | $3.30 / M input, $16.50 / M output (staging bills measured ~$3.27 / $16.44) | 2026-12-03, [Bedrock pricing](https://aws.amazon.com/bedrock/pricing/) |
| TypeSafe Jev 1.14 | Live slide decisions | $0.042 / M input tokens; output free | 2026-12-02, [TypeSafe models](https://docs.typesafe.ai/models) |
| Deepgram Nova-3 streaming (EU) | Live speech recognition | $0.0077 / audio minute (monolingual pay-as-you-go; promotions lower) | 2026-12-03, [Deepgram pricing](https://deepgram.com/pricing) |
| Cohere Command A | Spoken web search: search words and the answer | $2.50 / M input, $10 / M output | 2026-12-03, [Cohere pricing](https://cohere.com/pricing) |
| Cohere Embed v5 | Semantic slide retrieval (**off** on staging and production) | $0.12 / M (Pro), $0.08 / M (Fast) | 2026-12-03 |
| DuckDuckGo | Web search results and images | Free | — |
| Langfuse | Decision traces (asynchronous, never on the decision path) | Free tier | — |
| Sentry | Error reports (API, worker, desktop) | Free tier | — |
| AWS (below) | Hosting, database, storage, sign-in, networking | See [AWS](#aws) | Cost Explorer, 2026-12-03 |

The live estimate used by monitoring comes from the same table in
[`backend/src/buddy_api/pricing.py`](../backend/src/buddy_api/pricing.py).

## AWS

### Actual spend (Cost Explorer, usage before credits)

| Service | Oct 2026 | Nov 2026 | Dec 1–3 |
| --- | --- | --- | --- |
| ECS Fargate (API and worker containers) | $22.66 | $50.73 | $1.37 |
| Bedrock Claude Sonnet 4.6 | $8.83 | $35.63 | $0.92 |
| Elastic Load Balancing | $9.34 | $19.45 | $1.59 |
| RDS PostgreSQL | $7.85 | $16.42 | $1.32 |
| WAF (firewall) | $5.58 | $12.10 | $0.99 |
| VPC public IPv4 addresses | $2.73 | $5.64 | $0.15 |
| ECR (container images) | $0.36 | $4.51 | $0.75 |
| Secrets Manager | $0.75 | $2.15 | $0.25 |
| KMS (encryption keys) | $0.92 | $1.99 | $0.16 |
| S3, CloudFront, other | $0.09 | $0.50 | $0.01 |
| **Total usage** | **$59.12** | **$149.12** | **$7.50** |
| Credits applied | −$59.12 | −$140.89 | −$0.02 |
| **Paid** | **$0** | **$8.23** | **~$7.48** |

$200.03 of credits have been used and appear exhausted from December. CloudWatch, SQS,
Cognito (6 users, 4 monthly active), SNS and CloudFront requests stayed within the free tier.
AWS forecasts ~$115 for December, but that is trained partly on November's always-on days.

### Fixed versus per-use

Idle scale-to-zero was merged on 2026-11-22: the API and worker sleep after 30 idle minutes and
wake on the next request or queued job. The daily cost fell from ~$4.2 to ~$2.2 on idle days.

| Always on | Size | Per month |
| --- | --- | --- |
| Application load balancer | 1, internal, behind CloudFront | ~$19.7 |
| RDS PostgreSQL 17 | db.t4g.micro, 20 GB gp3, single-AZ | ~$16.6 |
| WAF | 2 web ACLs (Cognito, CloudFront), 1 rate rule each | $12.0 |
| ECR image storage | ~90 GB (605 images, **no lifecycle policy**, growing) | ~$9, rising |
| Secrets Manager | 8 secrets | $3.2 |
| KMS | 2 customer keys | $2.0 |
| S3, CloudWatch, Cognito, SQS, CloudFront | ~0.5 GB stored; within free tiers | ~$0.5 |
| **Fixed total** | | **~$63** |

| Per use | Rate |
| --- | --- |
| API task (0.5 vCPU, 2 GB) while awake | ~$0.034 / hour |
| Worker task (1 vCPU, 2 GB) while awake | ~$0.057 / hour |
| Public IPv4 for each awake task | $0.005 / hour |
| Both awake | ~$0.10 / hour (~$73 / month if never asleep; ~$15 / month at current use) |
| Bedrock | per call, see the paths below |

There is no NAT gateway (tasks use public IPs) and no VPC endpoints. Logs are kept 7 days on
staging (30 in production). Production would add a larger database (db.t4g.medium), two API
tasks and longer retention.

## Upload, analysis and validation

### The path

| Step | Where | What it does | Time (staging) | Paid call |
| --- | --- | --- | --- | --- |
| 1. Create the upload | API | Reserve the deck | ~0.3 s | — |
| 2. Send the file | API | The file goes through the API to S3 | 0.5 s p50, 6.1 s p90, up to 35 s (size and network) | — |
| 3. Queue | SQS → worker | Wake the worker if asleep; one job at a time | 0.3–3 s if idle; a deck can wait behind another (one wait: 8.7 min) | — |
| 4. Read the deck | Worker | PDF metadata and page manifest (PowerPoint: metadata and inspection) | 1.3–5.9 s | — |
| 5. Render pages | Worker | PDF pages for review and checks | 3.8 s p50, 9.5 s p90 | — |
| 6. **Analysis** | Worker → Bedrock | **One call per deck.** PDF: the whole document plus the prompt (~1,600 input tokens per page + ~3,000). PowerPoint: extracted text and geometry only (≤120 KB), no images | 31.6 s p50, 87 s p90, up to 195 s | Claude Sonnet 4.6 |
| 7. Ground the actions | Worker | Locate each action's text on its page | ~1 s per page (p90 2.9 s) | — |
| 8. **Execute every action** (PDF) | Worker | Run each zoom/highlight once in the headless player and save before/after images | 1.6 s p50 per action (p90 3.6 s; December average 4.1 s) | — |
| 9. **Visual QA** (PDF) | API → Bedrock | Claude judges each action's before/after pair; ready only if it works with ≥0.8 confidence | ~2.0–2.6 s per judgement; 5–10 s per action including execution and pacing | Claude Sonnet 4.6, one call per action |
| 9'. **Check on this PC** (PowerPoint) | Desktop + API → Bedrock | The owner's PowerPoint runs each action; Claude judges each attempt; up to 3 attempts with bounded corrections | ~14–15 s execution (cold PowerPoint) + ~2.8 s judgement per attempt | Claude Sonnet 4.6, one call per attempt |

Summaries and candidate actions are saved after step 7 (~40–80 s after the upload). The job
completes after step 8. In the worker job, executing actions is 61–80% of the time and the
Bedrock call 7–22%.

### Per deck: the four PDF decks in the 7-day logs

| Deck | Pages | Actions | Analysis tokens (in / out) | Analysis cost | Analysis call | Worker job | Upload to job done | Visual QA cost (*estimated*) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| A (12-02) | 12 | 46 | 22,019 / 3,233 | $0.126 | 27.7 s | 128.8 s | 162 s | $0.62 |
| B (12-03) | 10 | 119 | 19,757 / 6,427 | $0.171 | 48.6 s | 587.8 s | 588 s | $1.59 |
| C (12-03) | 12 | 56 | 22,181 / 4,942 | $0.155 | 40.9 s | 374.0 s | 897 s (523 s queued) | $0.75 |
| D (12-03) | 12 | 56 | 22,197 / 4,814 | $0.153 | 38.6 s | 368.6 s | 370 s | $0.75 |
| **Average** | **11.5** | **69** | **21,539 / 4,854** | **$0.151** | **39 s** | **365 s** | — | **$0.92** |

Over all 39 successful analysis calls since metrics began (2026-10-23): 1.08 M input and
0.18 M output tokens, **$6.61 in total, $0.17 per call on average** (median ~$0.12). There were
39 billed calls for 31 completed jobs, so some analysis was paid twice (retries after failures,
for example two 116k-token calls five minutes apart on 2026-11-14).

### Visual QA

- **PDF (automatic, on the server):** one judgement per action, ~3,350 input tokens (two
  1280×720 PNG screenshots plus the action) and ~140 output tokens: **~$0.0134 per action**,
  ~2.0–2.6 s per Bedrock call. Actions whose before and after images are identical are rejected
  without a call. Judgements run one after another, so a 46-action deck took ~4.5 minutes and
  175 actions ~33 minutes.
- **PowerPoint (owner-started "Check on this PC"):** ~4,166 input / 145 output tokens per
  judgement, **~$0.016 per attempt**, up to 3 attempts per action; ~17–18 s per attempt, mostly
  starting and driving PowerPoint.

### Averages

| | Per PDF deck | Per page | Per action |
| --- | --- | --- | --- |
| Analysis | $0.151 | $0.013 | $0.0022 |
| Visual QA | ~$0.92 (range $0.62–1.59 by action count) | ~$0.080 | $0.0134 |
| **Total model cost** | **~$1.07** | **~$0.093** | **~$0.0155** |
| Time, upload to all actions executed | 2–10 min | 31–59 s | ~5 s |

PDF decks average ~6 actions per page. PowerPoint analysis has no staging measurement yet
(its metrics were dropped until #302); *estimated* from the 120 KB input limit at ~$0.05–0.15
per deck, plus ~$0.016 per check attempt.

## Live presenting

### What happens when you speak

1. The desktop streams 16 kHz audio to the API, which relays it to **Deepgram** (EU). Deepgram
   finalises a phrase after 300 ms of silence; partial words arrive earlier.
2. **Instant commands** ("next slide", "the last slide", "zoom into the chart") are decided on
   the laptop: no network, no model.
3. Everything else is sent as the sentence grows: the API checks the session, reserves a rate
   slot, asks **Jev** with the slide on screen (a JPEG, uploaded once per slide change), and
   validates the answer.
4. The desktop applies the decision and draws it.

### Latency (staging, p50 / p95)

| Stage | Time | Source |
| --- | --- | --- |
| Speech finalised after the words end | ≥300 ms by design; 124 ms–2.7 s observed | Deepgram setting; local tests |
| Desktop: capture to request sent | 207 ms / 1.5 s | desktop log, 2026-12-03 |
| Network and API overhead outside the decision timers | 331 ms / 877 ms (~370 ms inside the API but untimed) | desktop log; API request log |
| Server: session read | 191 ms / 790 ms (and growing day by day) | CloudWatch |
| Server: rate reservation | 15 ms / 99 ms | CloudWatch |
| Server: **Jev** | 185 ms / 337 ms | CloudWatch |
| Server: validation | 13 ms / 109 ms | CloudWatch |
| **Server total** | **444 ms / 1.13 s** (1,079 decisions) | CloudWatch |
| Desktop: apply and draw | PDF ~0 / 16 ms; PowerPoint 531 ms / 2.0 s | desktop log |
| **Words to slide change: instant command** | **~205 ms / 374–574 ms** | desktop log, 2026-12-03 |
| **Words to slide change: model decision** | **~1.07–1.19 s / 1.84–1.90 s** | desktop log, 2026-12-03 |

**Buddy Mini adds no delay.** Measured by route on 2026-12-03: instant commands 211 ms (window)
against 204 ms (Mini); model decisions 1,191 ms against 1,071 ms. Mini looked slower overall only
because more model decisions happened while it was open.

The largest controllable parts are the session read (191 ms, now as long as Jev itself) and
~370 ms of untimed API overhead per request; both are worth investigating.

### Cost

| Item | Staging (2026-11-30 to 12-03) | Rate |
| --- | --- | --- |
| Speech | 127.9 stream-minutes | **$0.462 per stream-hour** (billed on streamed audio, silence included) |
| Jev | 935 calls × ~4,100 input tokens | **~$0.00017 per call**; ~2,900 of those tokens are the slide image |
| Decisions | 1,079 (32.5% action, 58.4% stay) | 8.4 per stream-minute, 7.3 reach Jev |
| Slide images | 228 stored | ~1.8 per stream-minute; no extra charge beyond Jev tokens |
| Web search | 12 searches | ~$0.005 per spoken search (two Cohere calls); image searches $0 |

| Unit | Cost |
| --- | --- |
| **Per hour presenting, staging mix** | **~$0.57**: Deepgram $0.46 + Jev ~$0.08 + search ~$0.03 |
| Per hour of non-stop speech (benchmark density, PDF) | ~$0.96: Jev $0.49 + Deepgram $0.46 + search ~$0.01 |
| Per hour with today's settings (*estimated*, unmeasured) | ~$1.5–1.9: decisions every word (4 characters), 4 in flight, whole-deck menu (~5,800 tokens per call) |
| Per minute | ~$0.010–0.016 |
| Per decision | ~$0.00015–0.00017 |
| Per successful PDF action (benchmark) | ~$0.0011 including speech time; Jev alone $0.00055 |
| Per successful PowerPoint action (benchmark) | Jev $0.0011–0.0018: a known defect drops the next automatic action after one, so ~3× PDF |

## Worked examples

| Scenario | Cost | Notes |
| --- | --- | --- |
| A 12-slide PDF, uploaded, checked and presented for 30 minutes | ~$1.07 + ~$0.29 = **~$1.36** | Plus ~$0.05 of servers awake for ~30 minutes |
| A 12-slide PowerPoint, analysed, ~56 actions checked once, presented 30 minutes | ~$0.10 + ~$0.90 + ~$0.29 = **~$1.29** (*estimated*) | Each failed check attempt adds ~$0.016 |
| A month with 10 decks and 10 hours of presenting | ~$10.7 + ~$5.7 = ~$16 usage | Plus ~$63 fixed AWS and ~$15 awake servers = **~$94** |
| An idle month | **~$63–65** | Fixed AWS only |

## Where to save

1. **Visual QA is 86% of a deck's model cost.** Fewer duplicate candidate actions per page, or
   judging only actions likely to be used, cut it directly. A cheaper vision model for the first
   attempt is worth an evaluation.
2. **Repeated analysis calls:** 39 billed calls for 31 jobs. Check why retries re-run Bedrock.
3. **ECR image storage grows without limit** (605 images, ~90 GB): a lifecycle policy keeping the
   last ~20 images per repository saves ~$8 / month and stops the growth.
4. **Speech is 80% of live cost:** Deepgram bills silence. Pausing the stream after a long
   silence (it already ends after 10 s without audio) or a negotiated rate matters most.
5. **Fixed AWS (~$63 / month):** the two WAF web ACLs ($12) and the load balancer ($20) are the
   largest items; they are needed for production-grade ingress, so revisit only for a cheaper
   staging profile.
6. **Latency:** the growing session read (191 ms p50) and ~370 ms of untimed API overhead are
   larger than Jev; the PowerPoint defect that drops the next automatic action also wastes calls.

## What is measured now, and the gaps

Live monitoring ([operations monitoring](operations-monitoring.md)) records, from #296 and #302:
every paid call's tokens or audio seconds and estimated cost (`Buddy/Cost`, including visual QA
judgements), cost per presentation and per action, words-to-slide time (instant or model,
window or Mini), PowerPoint processing stages, and visual QA judgement and check outcomes and
times. Before them, these numbers had to be reconstructed as above.

Gaps in this document:

- Staging logs keep 7 days, so per-deck detail covers 4 PDF decks; live metrics start 2026-11-30.
- PowerPoint analysis and today's live settings are *estimated*; the cost benchmark ran on older
  code (decisions every 10 characters, 2 in flight).
- Visual QA per action is inferred from account-wide Bedrock minute data, which also includes
  development use (Sonnet 4.6 account-wide over 60 days: 1,614 calls, ~$50, of which Buddy's own
  analysis metric covers $6.61).
- Successful (not only proposed) live actions are not visible on the server.
- Deepgram pricing with `mip_opt_out` and Cohere's current plan are unverified list prices.
- Staging has a planning allowance of $75–105 / month ([staging acceptance](staging-acceptance.md)).

## Sources

- AWS: Cost Explorer (`get-cost-and-usage` by service, usage type and record type; forecast),
  `describe-*` calls for ECS, RDS, ELB, CloudFront, WAF, ECR, S3 and CloudWatch, and
  `infra/terraform/modules/environment/*.tf`, `infra/cloudformation/*.yaml`.
- Analysis and visual QA: `Buddy/Operational` metrics (2026-10-23 on), worker logs (2026-11-27 to
  12-03), `AWS/Bedrock` per-minute metrics, `backend/src/buddy_api/analysis/`, `validation/`,
  `preflight/`, `processing/`, and `evaluation/native-execution` for player execution times.
- Live: `Buddy/Live` metrics (2026-11-30 to 12-03), API decision logs (2026-11-26 to 12-03), the
  desktop log, [operating cost](operating-cost.md) and its runs, [presentation latency](presentation-latency.md),
  [presentation agent](presentation-agent.md), [speech recognition](speech-recognition.md),
  [voice web search](voice-web-search.md) and `evaluation/continuous-listening`.
