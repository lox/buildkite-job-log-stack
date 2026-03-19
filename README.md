# Buildkite Job Log Search Stack

This project scaffolds a customer-owned AWS stack that accepts Buildkite's archived job logs in S3, indexes them into OpenSearch Serverless, and exposes a lightweight search UI for full-text log search and recent error discovery.

The stack is written as AWS SAM, which synthesizes to CloudFormation. That keeps the infrastructure deployable with one template while still making the Lambda code practical to maintain.

## What it deploys

- An S3 bucket with the bucket policy Buildkite needs for private log archiving.
- An SQS queue and DLQ so S3 notifications do not directly backpressure the indexer.
- A Lambda indexer that:
  - pulls archived `.log` objects from S3,
  - removes ANSI control codes,
  - chunks logs into searchable documents,
  - extracts likely error spans,
  - enriches results from Buildkite GraphQL when a token is supplied,
  - writes documents into OpenSearch Serverless.
- A DynamoDB metadata cache so repeated job/build lookups do not hammer Buildkite.
- An OpenSearch Serverless search collection.
- A small HTTP UI and JSON API for search and recent error views.
- A manually invoked backfill Lambda for historical S3 objects already present before the queue was attached.

## Architecture

```mermaid
flowchart LR
    BK["Buildkite log archiver"] --> S3["Customer S3 bucket (us-east-1)"]
    S3 --> SQS["SQS ingest queue"]
    SQS --> IDX["Indexer Lambda"]
    IDX --> DDB["DynamoDB metadata cache"]
    IDX --> GQL["Buildkite GraphQL (optional)"]
    IDX --> AOSS["OpenSearch Serverless"]
    UI["HTTP API + UI Lambda"] --> AOSS
    OPS["Operator browser"] --> UI
```

## Important constraints

- Deploy this stack in `us-east-1`. Buildkite's current private S3 log archive support requires the archive bucket to live there.
- Buildkite's object key shape is fixed as `{organization_uuid}/{pipeline_uuid}/{build_uuid}/{job_uuid}.log`, optionally under a prefix you configure.
- Buildkite's private archive bucket currently uses `SSE-S3`, not `SSE-KMS`.
- Once Buildkite archives the log to the customer bucket, that bucket becomes the durable copy of the log.

References:

- [Buildkite log output management](https://buildkite.com/docs/pipelines/configure/managing-log-output)
- [Buildkite private S3 changelog entry](https://buildkite.com/resources/changelog/82-archiving-build-logs-to-private-s-3-buckets/)
- [Buildkite GraphQL builds cookbook](https://buildkite.com/docs/apis/graphql/cookbooks/builds)
- [AWS OpenSearch Serverless CloudFormation docs](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/AWS_OpenSearchServerless.html)

## Deploy

1. Install the AWS SAM CLI and configure AWS credentials for the target account.
2. Build the application:

```bash
sam build
```

`sam build` will vendor the Lambda-side Python dependency from [`src/requirements.txt`](/Users/lachlan/Develop/job-log-stack/src/requirements.txt).

3. Deploy it in `us-east-1`:

```bash
sam deploy \
  --stack-name buildkite-log-search \
  --region us-east-1 \
  --capabilities CAPABILITY_IAM
```

4. Capture the stack outputs:
   - `RawLogsBucketName`
   - `RawLogsPrefix`
   - `SearchUiUrl`
5. Send Buildkite support the bucket name and prefix so they can complete private log archive setup for the organization.
6. If you want richer metadata than UUIDs, redeploy with a Buildkite GraphQL token:

```bash
sam deploy \
  --stack-name buildkite-log-search \
  --region us-east-1 \
  --capabilities CAPABILITY_IAM \
  --parameter-overrides BuildkiteGraphqlToken=YOUR_TOKEN
```

## Existing bucket mode

If the logs already live in an existing S3 bucket, deploy with `ExistingBucketName` instead of creating a new bucket:

```bash
sam deploy \
  --stack-name buildkite-log-search \
  --region us-east-1 \
  --capabilities CAPABILITY_IAM \
  --parameter-overrides ExistingBucketName=your-existing-bucket ArchivePrefix=buildkite/logs
```

In this mode the stack:

- skips creating the archive bucket,
- reads and backfills from the named bucket,
- exposes the queue ARN you can wire to manually for live `ObjectCreated` notifications.

What it does not do in this mode:

- it does not attach a bucket policy to the existing bucket,
- it does not manage the existing bucket's notification configuration.

That means historical import works immediately, but continuous live ingest from the existing bucket requires you to configure S3 notifications on that bucket to the stack's `IngestQueueArn` output.

## UI behavior

The UI is intentionally small and operationally focused:

- Search full-text log chunks across the recent archive window.
- Filter by pipeline slug and branch.
- Highlight matching fragments.
- Show recent error fingerprints deduplicated by a normalized hash.
- Link back to the originating Buildkite build and job when Buildkite metadata is available.

## Backfill historical logs

If the bucket already contains logs before the notification configuration was attached, invoke the backfill Lambda manually:

```bash
aws lambda invoke \
  --region us-east-1 \
  --function-name <BackfillFunctionName> \
  --payload '{"limit":250}' \
  response.json
```

If `next_continuation_token` is present in the response, invoke it again with:

```bash
aws lambda invoke \
  --region us-east-1 \
  --function-name <BackfillFunctionName> \
  --payload '{"limit":250,"continuation_token":"..."}' \
  response.json
```

## Local verification

Run the parser tests with:

```bash
python3 -m unittest discover -s tests
```

You can also invoke the indexer locally with SAM by wrapping the sample S3 event in an SQS body envelope.

## Hardening follow-ups

- Replace basic auth with Cognito, an ALB auth layer, or a private network boundary before exposing the UI broadly.
- Add CloudWatch alarms for queue depth, Lambda failures, and OpenSearch ingestion errors.
- Add retention/lifecycle policy decisions for the raw log bucket after clarifying compliance requirements.
- If ingest volume grows beyond Lambda comfort, move the worker to ECS/Fargate while keeping the queue and index schema intact.
