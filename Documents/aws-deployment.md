# Deploying on AWS: a plan

Written 7 December 2026. **A plan only: nothing has been provisioned**, no AWS account was
used, and no code was changed for it. Prices are on-demand for US East (Ohio), read on 7
December 2026 from AWS's own price list files and pages (listed under Sources), and will
drift. Any Dockerfile or configuration shown here is untested, because the machine this was
written on has no Docker.

## What the deployment has to respect

These come from the code as it is, and each one shapes the plan.

| Fact about the code | Consequence |
|---|---|
| Budgets, reservations for running questions, Stop signals and "busy" flags live in the process's memory (`limits.py`, `service.py`). | **Exactly one process.** One instance or one task, never two, including during a deployment. A deployment stops the old process before starting the new one: about a minute of downtime, and any question running at that moment is lost. |
| Accounts, sessions, conversations and usage are in `data/conversations.db`, SQLite in WAL mode (`appdb.py`). | It needs a **real local disk**. WAL keeps a shared-memory file beside the database, which is not safe on a network file system such as EFS. |
| The datasets are SQLite files opened read-only (`synthea.db` 113 MB, `um.db` 0.2 MB). Only `load_data` writes them, and no admin job runs it. | They can be mounted **read-only** on the server, a fourth layer under the validator, the authorizer and the read-only connection. |
| The interface calls `/api/...` on its own origin, and the cross-site check accepts only listed origins. | The built interface and the service must be served **from one domain**. |
| The answer stream and the admin job stream are server-sent events. A model call can be silent for a while before its next event. | A load balancer's idle timeout can cut a long answer. The stream needs a heartbeat. |
| The sign-in and email throttles key on `request.client.host` (`account_routes.py`). | Behind a load balancer every request comes from the balancer's address. uvicorn must be told to trust the forwarded client address. |
| `serve.py` refuses to listen beyond localhost unless cookies are HTTPS-only. Google sign-in and email links are built from `SQL_AGENT_PUBLIC_URL`. | HTTPS ends at the load balancer. The public URL, Google's redirect URI and the allowed origins must all name the real domain. |
| Questions, schema text and query results go to the Anthropic API (`Documents/security.md`). | Fine for Synthea and Telligen's synthetic UM files. **Real patient or member data needs a decision first** (see "Real data and where the model runs"). |

## Recommended architecture

A single small EC2 instance with its own disk, behind an Application Load Balancer. It is the
cheapest choice that keeps SQLite as it is, so it needs only the small code changes listed
below, not a database migration.

```mermaid
flowchart LR
    user[Browser] -->|HTTPS| r53[Route 53<br/>agent.example.org]
    r53 --> alb[Application Load Balancer<br/>ACM certificate, HTTP to HTTPS redirect,<br/>idle timeout 300 s]
    subgraph vpc[VPC, two public subnets]
        alb -->|HTTP, only from the ALB's security group| ec2
        subgraph ec2[EC2 t4g.medium, one instance]
            nginx[nginx<br/>built interface, SPA fallback,<br/>proxies /api with buffering off] --> app[uvicorn: sql_agent.serve<br/>one process]
            app --> data[(EBS gp3 /srv/data<br/>conversations.db, logs)]
            app --> ds[(datasets, read-only<br/>synthea.db, um.db)]
        end
    end
    app -->|HTTPS| anthropic[Anthropic API]
    app -.->|at start| sm[Secrets Manager]
    app -.-> cw[CloudWatch Logs and alarms]
    backup[AWS Backup<br/>daily EBS snapshots] -.-> data
    gh[GitHub Actions<br/>OIDC role] -->|image| ecr[ECR] -.->|pull on deploy| ec2
```

- **Network.** The instance sits in a public subnet so it can reach the Anthropic API without
  a NAT gateway ($0.045 an hour, about $33 a month before data). Its security group accepts
  traffic only from the load balancer's security group, and nothing on port 22: shell access
  goes through Systems Manager Session Manager.
- **Inside the instance.** Docker runs two containers from the project's image: nginx serves
  the built Angular files and passes `/api` to uvicorn on the same host. The datasets are
  mounted read-only (`:ro`, owned by root, mode 0444). `conversations.db` and the logs are on a
  separate gp3 volume, so the instance can be replaced without losing them.
- **Graviton (ARM).** The t4g instances are about 20% cheaper than t3. Every Python dependency
  needs an ARM wheel for Python 3.14. This has not been checked; the image build will show it.
  The fallback is t3.medium ($0.0416 an hour).

## Compute options compared

| | EC2 (recommended to start) | ECS on Fargate | App Runner |
|---|---|---|---|
| Status | Available | Available. ECS Express Mode sets up the service, load balancer and scaling for you at no extra charge | **Closed to new customers**; AWS adds no new features and points to ECS Express Mode. Not on AWS's HIPAA-eligible list |
| Disk for SQLite | An EBS volume that outlives the instance | An ECS-managed EBS volume attaches to one task, is new at each launch (optionally from a snapshot), and is **deleted when the task stops**. EFS works but is a network file system | Ephemeral storage only (3 GB) |
| Streaming | Through the ALB, idle timeout up to 4,000 s | The same | 120-second request limit in total, too tight for a long answer |
| One process | One instance, stop then start | Desired count 1, deployment minimum 0% and maximum 100% | Scales by itself; one instance would have to be forced |
| What has to change | Small changes only (below) | Move `conversations.db` to PostgreSQL (RDS) first, because the task has no lasting disk | Not considered further |
| Compute price | t4g.medium $0.0336 an hour, about $24.50 a month; t4g.small $0.0168 | ARM, 1 vCPU and 2 GB: $0.03238 per vCPU-hour plus $0.00356 per GB-hour, about $28.80 a month (x86 about $36) | $0.064 per active vCPU-hour, $0.007 per GB-hour |
| Who patches the OS | We do (Amazon Linux 2023 with automatic security updates, or a monthly instance refresh) | AWS | AWS |

**Recommendation:** EC2 now. It runs the code as it is, with no migration. Move to Fargate
(through ECS Express Mode) with RDS PostgreSQL when Telligen wants AWS to patch the servers or
wants the app database managed and Multi-AZ. That move is a real piece of work: `appdb.py`,
`conversations.py`, `accounts.py` and `usage.py` use SQLite directly, and their migrations
would need a PostgreSQL version.

## The database, and keeping the agent read-only

There are two kinds of database here, and they are kept apart.

**The datasets** (what the agent queries). Today these are SQLite files. On EC2 they stay as
files:

1. The validator: one SELECT, no writes, no system tables (`sql_guard.py`).
2. The SQLite authorizer: identity columns blocked, writes refused (`db.py`).
3. The connection opened with `mode=ro`, a row cap and a timeout (`db.py`).
4. New on the server: the files are read-only to the process. The container mount is `:ro`,
   and the files belong to root with mode 0444. Rebuilding a dataset is a maintenance task
   done through Session Manager, never from the web.

If the datasets move to PostgreSQL (roadmap Step 24, documented only), the same layers carry
over: a separate login role that can only `SELECT`; column privileges that leave out the
identity columns; `default_transaction_read_only = on` and a `statement_timeout` on that role;
and a separate database or schema from the app's own data. The validator and the row cap
stay in front of it.

**The app database** (accounts, sessions, conversations, usage):

| | SQLite on an EBS volume (recommended now) | RDS PostgreSQL |
|---|---|---|
| Change to the code | None | Port four modules and their migrations, plus tests |
| Cost | Part of the volume: 10 GB gp3 at $0.08 per GB-month, $0.80 | db.t4g.micro $0.016 an hour, about $11.70 a month, plus 20 GB at $0.115, $2.30. Multi-AZ about doubles it |
| Backups | EBS snapshots plus a nightly online copy (below) | Automatic, with point-in-time restore |
| Fits | One process, tens of users | Fargate, several processes later (budgets would then also have to move out of memory) |

Aurora Serverless v2 can now pause at zero capacity ($0.12 per ACU-hour when running), but it
takes 15 to 30 seconds to resume, which a sign-in would feel. It is not worth it at this size.

## Secrets

The service reads its settings from environment variables (and from `Backend/.env` when
present, which a server must not have). Four values are secret: `ANTHROPIC_API_KEY`,
`SQL_AGENT_GOOGLE_CLIENT_SECRET`, `SQL_AGENT_SMTP_PASSWORD`, and the Google client ID, kept with
its secret for tidiness.

- Store each one in **AWS Secrets Manager** ($0.40 a secret a month, $0.05 per 10,000 reads,
  so about $1.60 a month).
- **EC2:** the instance role may read only those four secrets. A start-up script reads them and
  writes an environment file to `/run` (memory only, mode 0600) for the container. Nothing is
  written to the disk or baked into the image.
- **ECS:** the task definition's `secrets` field injects them as environment variables, and the
  task execution role is the only reader.
- Settings that are not secret (`SQL_AGENT_PUBLIC_URL`, `SQL_AGENT_REGISTRATION`, budgets, model)
  go in the same environment file or the task definition, kept in the repository as a
  template.
- Rotate the Anthropic key by adding a new key in the Console, updating the secret, restarting
  the service and then revoking the old key. The image must never contain `.env`; the
  `.dockerignore` lists it.

## Sign-in, HTTPS and the domain

- **Certificate:** a public certificate from AWS Certificate Manager on the ALB's HTTPS
  listener. Public certificates cost nothing and renew themselves. Port 80 only redirects to
  443.
- **Domain:** a Route 53 hosted zone ($0.50 a month) with an alias record to the ALB (alias
  queries to a load balancer are free), or a CNAME at whoever holds Telligen's domain.
- **App settings for the real domain:** `SQL_AGENT_SECURE_COOKIES=true` (already the default),
  `SQL_AGENT_PUBLIC_URL=https://agent.example.org`, `SQL_AGENT_CORS_ORIGINS` set to the same
  origin, and `SQL_AGENT_REGISTRATION=closed` so that only admins create accounts.
- **Google sign-in:** add `https://agent.example.org/api/auth/google/callback` (`CALLBACK_PATH` in
  `google_login.py`) as an authorised redirect URI in the Google project. Google sign-in has never
  been checked live; do that on the deployed domain.
- **Email links:** an SMTP account (or Amazon SES, not priced here). Email is not yet checked
  live either.
- **First admin:** created on the server through Session Manager with
  `python -m sql_agent.users create ... --admin`, with the password typed by the person who
  will own the account.
- **Optional:** AWS WAF with a rate-based rule in front of the ALB, on top of the app's own
  sign-in throttle. Not priced here.

## Streaming through the load balancer

The ALB passes server-sent events as an ordinary HTTP response. It supports HTTP/2 on HTTPS
listeners. What can break a stream is its **idle timeout**: 60 seconds by default, and AWS's
advice is to send at least a byte within each period. The settings:

- ALB idle timeout **300 seconds** (allowed range 1 to 4,000). An answer is well under that:
  the slowest in the final evaluation took 29 seconds.
- The service sends a **heartbeat comment** (`: keep-alive`) every 15 seconds on
  `/api/ask/stream` and on the admin run stream. This is a code change; see the list below.
- nginx: `proxy_buffering off`, `proxy_read_timeout 300s` and HTTP/1.1 to uvicorn. The service
  already sends `Cache-Control: no-cache` and `X-Accel-Buffering: no` on both streams.
- A dropped connection does not stop the question. The run finishes in the background and is
  stored, which the interface already handles on reload.

## Logs and monitoring

| What | Where | Note |
|---|---|---|
| Container output (uvicorn, errors, start-up summary) | CloudWatch Logs through the Docker `awslogs` driver | 30-day retention |
| `logs/requests.jsonl` and `logs/runs.jsonl` | Kept on the data volume, and tailed to CloudWatch by the CloudWatch agent | `runs.jsonl` holds questions, answers and SQL but not data rows. Retention 30 days, read access limited to admins |
| ALB access logs | Off to start | Turn on if needed (they go to S3) |

Price: ingestion $0.50 per GB and storage $0.03 per GB-month. This service writes far less
than the 5 GB free allowance.

Alarms ($0.10 each a month; the first ten are free):

1. The ALB target is unhealthy for 2 minutes (health check `GET /api/health`, which makes no
   model call).
2. Target 5xx responses above a handful in 5 minutes.
3. EC2 status check failed, with the automatic recover action.
4. Data volume over 80% full (CloudWatch agent).
5. Memory over 90% (CloudWatch agent).
6. An AWS Budgets alert on the month's AWS bill.
7. Model spend is watched in the app (the admin Usage tab and per-person limits), and a monthly
   spending limit is set in the Anthropic Console as a hard stop.

## Backups

- **EBS snapshots** of the data volume every night through AWS Backup, kept 14 days, and
  monthly ones kept a year. Price: $0.05 per GB-month, charged only on changed blocks, so
  cents.
- **A consistent copy of `conversations.db` every night,** made with SQLite's online backup
  (as the project already does for browser checks), to an S3 bucket with versioning. A
  snapshot taken while the file is written is usually fine for WAL, but an online backup is
  certain.
- **The datasets need no backup.** They rebuild from the source files with `load_data`. Keep
  those files (the Synthea CSVs and Telligen's UM workbooks) in a private S3 bucket.
- **The image** is in ECR, tagged with the commit ($0.10 per GB-month).
- **Restore drill** before go-live: build a fresh instance from a snapshot, start the service,
  and sign in.

## Building and deploying (CI/CD)

GitHub Actions, since the repository is already on GitHub:

1. On a pull request: backend tests (`pytest -q`, no network), interface tests and the
   production build. This already runs locally; in CI it needs no secrets.
2. On a tagged release, after a person approves the "production" environment in GitHub:
   build the ARM image (interface build plus backend), push it to ECR with the commit as its
   tag, then deploy.
3. **AWS access through OpenID Connect:** GitHub Actions assumes an IAM role that may only push
   to this one ECR repository and send the deploy command. There are no long-lived AWS keys
   in GitHub.
4. **Deploy on EC2:** Systems Manager Run Command on the instance pulls the tag and restarts
   the containers (stop, then start). **On ECS:** update the service with the new task
   definition.
5. **Roll back** by deploying the previous tag. A tag that ran a database migration cannot
   roll back past it: older code refuses a newer `conversations.db` (v4.2.0 already refuses
   schema 8). Take a snapshot before deploying a release that migrates.

AWS CodePipeline and CodeBuild ($0.005 per build-minute on general1.small, 100 minutes free)
would do the same inside AWS. GitHub Actions is simpler here.

## Monthly cost

Infrastructure for the recommended setup, 730 hours a month, Ohio:

| Item | Monthly |
|---|---|
| EC2 t4g.medium ($0.0336 an hour) | $24.53 |
| EBS gp3, 20 GB system plus 10 GB data ($0.08 per GB-month) | $2.40 |
| Snapshots and the nightly copies | about $1 |
| Application Load Balancer ($0.0225 an hour, plus $0.008 per LCU-hour at a fraction of an LCU) | about $19 |
| Public IPv4 addresses: the instance and the ALB's two ($0.005 an hour each) | $10.95 |
| Secrets Manager, 4 secrets | $1.60 |
| Route 53 hosted zone | $0.50 |
| CloudWatch logs and alarms | about $1 |
| ECR | $0.10 |
| **Total** | **about $61** |

- **Smaller:** a t4g.small instead (2 GB) brings it to about $49. Memory may be tight with
  pandas, an admin job and nginx together.
- **The Fargate and RDS setup:** an ARM task with 1 vCPU and 2 GB ($28.84), db.t4g.micro with
  20 GB ($14), and the same ALB, addresses and the rest, comes to about $76 before the porting
  work.
- **A setup for real patient data:** private subnets with a NAT gateway (+$33 and $0.045 per
  GB) or VPC endpoints ($0.01 per endpoint-hour each), Multi-AZ RDS, and WAF. Expect roughly
  $150 to $200 a month for infrastructure. This is an estimate, not a priced design.

**The models cost more than the servers.** Measured on 7 December 2026, a question costs about
$0.12 on Opus 5.5 and $0.003 on Haiku 5.5 with prompt caching off, and about $0.03 on Opus 5.5
with caching on and questions back to back (`Documents/evaluation.md`). Take 30 people each
asking 10 questions a working day, 6,300 questions a month:

| Model | Caching off | Caching on |
|---|---|---|
| Opus 5.5 | about $760 | about $200 back to back, $470 with the cache empty at each question |
| Haiku 5.5 | about $20 | about $6 to $13 |

The per-person limits from item 3 and the service's daily budget are what keep this bounded.
Switching prompt caching on is a separate decision.

## Real data and where the model runs

The AWS setup above changes nothing about where the model runs: answers still go to
Anthropic's API.

- **Anthropic's API under a BAA.** Anthropic offers a business associate agreement for HIPAA-ready
  services, including its own API. The organisation's primary owner signs it, and Anthropic's
  sales team enables it. The Batch and Files APIs are not covered; this project uses neither.
  No code change.
- **Claude on Amazon Bedrock, inside Telligen's AWS account.** Bedrock lists the models this
  project uses (Opus 5, Opus 5.5, Sonnet 5, Sonnet 5.5, Haiku 5.5). It is HIPAA eligible, does
  not use inputs or outputs for training, and does not share them with the model provider.
  For these models in the US regions it offers only cross-region endpoints:
  - **US Geo**, which stays within us-east-1, us-east-2 and us-west-2, costs 10% more than
    Anthropic's prices.
  - **Global** costs the same as Anthropic's prices but may route outside the US.

  For patient data, use US Geo. This needs code changes:
  - a Bedrock chat client in `llm.py` (for example from the `langchain-aws` package, a new
    dependency);
  - Bedrock model IDs in `models.py`;
  - a check of whether the server-side refusal fallback and native structured output behave
    the same there, which has not been verified.

  Then run `check_setup --all-models` and the evaluation again, which is a paid run.
- **Either way,** the steps in `Documents/security.md` under "Before this runs on real data" still
  apply: rerun the attack catalogue on the real tables, decide a minimum group size, and review
  the budgets.

## Hosting a local model (if item 8 goes ahead)

A model with open weights would run on a GPU instance in the same VPC, reachable only from the
app's security group. It would serve an API through vLLM or Ollama. Which model, and whether
it is good enough, is item 8's question (`Documents/local-models.md`).

| Instance | GPU | Per hour | Always on | Working hours (220 h) |
|---|---|---|---|---|
| g6.xlarge | 1 × NVIDIA L4, 24 GB | $0.8048 | $588 | $177 |
| g5.xlarge | 1 × NVIDIA A10G, 24 GB | $1.006 | $734 | $221 |
| g6e.xlarge | 1 × NVIDIA L40S, 48 GB | $1.861 | $1,359 | $409 |

- Add a gp3 volume for the weights (100 GB at $0.08, $8 a month).
- A schedule (EventBridge Scheduler) can start the instance before working hours and stop it
  after.
- There is no per-token charge. Against the table above, a GPU instance pays for itself only
  if usage is heavy or the data cannot leave the account.
- Bedrock's US Geo endpoint is the other way to keep data in AWS without running a GPU.

## Code changes needed before deploying

None of these is made yet; each needs a go-ahead and its own tests.

1. **Stream heartbeat:** a comment line every 15 seconds on `/api/ask/stream` and the admin run
   stream.
2. **Trust the forwarded client address:** a setting in `serve.py` passed to uvicorn as
   `proxy_headers=True` and `forwarded_allow_ips` (the VPC's range), so the throttles see real
   client addresses.
3. **Container image:**
   - A `Dockerfile`, multi-stage: the Angular build, then Python 3.14 slim with the backend.
     It runs as a non-root user and holds no data, `.env` or logs.
   - A `.dockerignore`.
   - An nginx configuration with the SPA fallback (`try_files $uri /index.html`) and the
     streaming settings above.
4. **The admin "tests" job** runs pytest from inside the service. Either leave the tests out of
   the image and hide that job in production, or keep them in. Decide which.
5. **Health check:** `/api/health` already makes no model call. Confirm it returns quickly when
   the dataset file is missing, so the ALB marks the target unhealthy rather than waiting.
6. **Only for Fargate:** the app database on PostgreSQL, and the budgets and Stop signals out of
   memory if more than one task is ever wanted.

## Rollout checklist

1. Decide the open points at the end of this document: whose AWS account, which domain, which
   region, and whether any real data will be used.
2. Create or choose the AWS account:
   - turn on MFA for the root user and lock it away;
   - make a named admin user or IAM Identity Center user;
   - set an AWS Budgets alert.
3. Make the code changes above, with tests, on a branch. Build the image in CI and check that
   every dependency installed on ARM.
4. Create the network: VPC, two public subnets in two availability zones, and security groups
   (ALB: 80 and 443 from anywhere; instance: the app port from the ALB's group only).
5. Create the ECR repository and the GitHub OIDC role, then push the first image.
6. Store the four secrets in Secrets Manager. Create the instance role, which may read them,
   pull from ECR, write logs and use Session Manager.
7. Launch the EC2 instance (Amazon Linux 2023, t4g.medium) with the data volume. Install Docker
   and the CloudWatch agent.
8. Copy the datasets on to the read-only path, or build them on the server with `load_data`.
   Then run `check_semantics` and `check_security` for both datasets there.
9. Start the containers. Check `/api/health` from the instance.
10. Request the ACM certificate and validate it by DNS. Create the ALB: HTTPS listener with the
    certificate, HTTP redirect, target group with health check `/api/health`, idle timeout 300
    seconds.
11. Point the domain at the ALB. Set the public URL, allowed origins and closed registration.
    Add the Google redirect URI.
12. Create the first admin through Session Manager, with the owner typing the password.
13. Smoke test on the real domain:
    - sign in;
    - ask a question and watch the steps stream;
    - ask a long question and check it is not cut off at 60 seconds;
    - reload during a question;
    - download a report;
    - switch datasets as an admin;
    - test Google sign-in and a reset email for the first time live.
14. Set up AWS Backup and the nightly copy, then do the restore drill.
15. Create the alarms, and set a monthly limit in the Anthropic Console.
16. Write the runbook: deploying, rolling back, rotating the key, restoring, rebuilding a
    dataset.
17. Go live for a small group. Review usage and cost after the first week.

**Rollback:**
- A bad release goes back to the previous image tag.
- A bad migration goes back to the pre-deploy snapshot.
- A lost instance comes back from the volume or the latest snapshot.

## Open points

- **Whose AWS account it runs in** (Telligen's or a project account), and who holds admin.
- **Domain name, and region.** Ohio is assumed; Bedrock's US Geo endpoints include it.
- **Whether real patient or member data will ever be used.** That decides between Anthropic's
  API under a BAA and Bedrock, and whether the private-subnet design is needed now.
- **EC2 now and Fargate with RDS later**, or straight to Fargate with the porting work.
- **Whether to switch prompt caching on in production.** It cut model cost by two thirds or more
  in the evaluation.

## Sources

All read on 7 December 2026.

- Prices: AWS Price List files for US East (Ohio),
  `https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/<service>/current/us-east-2/index.json`,
  for AmazonECS, AWSELB, AmazonVPC, AmazonEC2, AmazonEFS, AWSSecretsManager, AmazonCloudWatch,
  AmazonECR, AmazonRDS, CodeBuild and AmazonBedrockFoundationModels. EC2 instance prices are
  from the EC2 pricing page's data file for Ohio Linux on-demand.
- [Fargate pricing](https://aws.amazon.com/fargate/pricing/)
- [EBS volumes with ECS](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/ebs-volumes.html)
- [EFS volumes with ECS](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/efs-volumes.html)
- [App Runner availability change](https://docs.aws.amazon.com/apprunner/latest/dg/apprunner-availability-change.html),
  [App Runner pricing](https://aws.amazon.com/apprunner/pricing/),
  [App Runner limits](https://docs.aws.amazon.com/apprunner/latest/dg/develop.html),
  [App Runner overview](https://aws.amazon.com/apprunner/)
- [ALB attributes and idle timeout](https://docs.aws.amazon.com/elasticloadbalancing/latest/application/edit-load-balancer-attributes.html),
  [ALB listeners](https://docs.aws.amazon.com/elasticloadbalancing/latest/application/load-balancer-listeners.html)
- [ACM pricing](https://aws.amazon.com/certificate-manager/pricing/),
  [Route 53 pricing](https://aws.amazon.com/route53/pricing/),
  [AWS Backup pricing](https://aws.amazon.com/backup/pricing/)
- [Aurora Serverless v2 auto-pause](https://docs.aws.amazon.com/AmazonRDS/latest/AuroraUserGuide/aurora-serverless-v2-auto-pause.html)
- [Bedrock model cards](https://docs.aws.amazon.com/bedrock/latest/userguide/model-cards.html),
  [Bedrock FAQs](https://aws.amazon.com/bedrock/faqs/),
  [Claude pricing](https://platform.claude.com/docs/en/about-claude/pricing)
- [Anthropic BAA](https://support.claude.com/en/articles/8114513)
- [HIPAA eligible services](https://aws.amazon.com/compliance/hipaa-eligible-services-reference/)
  (updated 16 November 2026)
- [GPU instances: G5](https://aws.amazon.com/ec2/instance-types/g5/),
  [G6](https://aws.amazon.com/ec2/instance-types/g6/),
  [G6e](https://aws.amazon.com/ec2/instance-types/g6e/)

Not checked against an AWS page:
- that Parameter Store's standard parameters are free (Secrets Manager is used instead, so
  nothing depends on it);
- whether a VPC interface endpoint is charged per availability zone;
- an AWS note on SQLite over NFS. The WAL limit stated above is SQLite's own: WAL does not
  work over a network file system.
