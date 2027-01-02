# infra: the S3 bucket, Athena and the daily top-up

Terraform code for one private S3 bucket in `ap-southeast-2` (encrypted, public access blocked, unfinished uploads removed after 7 days), an optional monthly cost alert, Athena (`athena.tf`: a Glue database, three tables over the lake and a workgroup) and the daily top-up in the cloud (`topup.tf`: a Lambda function, a daily schedule, an alarm and an email).

**Status:** everything in this folder is applied: the bucket, the budget, Athena (three tables and the workgroup), the daily top-up (`topup.tf`) and the GitHub role for the dbt run (`github_oidc.tf`). Tests compare the files with the code (`tests/test_topup_infra.py`, `tests/test_github_dbt_daily.py`).

## Steps (from the project root, with `aws login` done)

```bash
cd infra
terraform init        # downloads the AWS and random providers
terraform validate    # checks the code
```

Cost alert (optional): copy `terraform.tfvars.example` to `terraform.tfvars` (git-ignored) and write your email in it. Without an email, the budget is skipped.

```bash
terraform plan        # shows what will be created: read it
terraform apply       # type yes
terraform output      # shows the bucket name and the upload command
```

Copy the lake to S3 (from the project root; the command is in `terraform output upload_command`):

```bash
aws s3 sync lake s3://<bucket name>/lake --exclude "_quarantine/*" --region ap-southeast-2
```

Remove everything when you do not need it (the lake can be rebuilt from the API):

```bash
terraform destroy
```

## Athena

`athena.tf` adds four resources and changes one: the bucket gets a second lifecycle rule that removes Athena result files after 7 days.

| Resource | What it is |
|---|---|
| `aws_glue_catalog_database.lake` | The database `mandimind` |
| `aws_athena_workgroup.lake` | Workgroup `mandimind`: results go to `s3://<bucket>/athena-results/` by default, and a query that would scan more than 1 GB is stopped. It does not force the results location: dbt then writes its tables to `s3://<bucket>/dbt/`, which the 7-day rule does not touch (see the comment in `athena.tf`) |
| `aws_glue_catalog_table.weather_raw` | The raw lake, partitioned by `year` and `city` |
| `aws_glue_catalog_table.weather_curated` | The Spark output, partitioned by `year`; `city` is a column |

Register the partitions of the raw table after each upload of new city-years (`terraform output athena_repair_command` prints the command). The curated table does not need this: it uses partition projection, so Athena finds the `year=` folders by itself.

`sql/athena/compare.sql` has the same three queries for both tables. `python pipelines/athena_compare.py` runs them 3 times each through the AWS CLI (it needs an `aws login` session), keeps the middle value of "Data scanned" and the run time, checks that both tables give the same answer and writes `sql/athena/compare_results.md`. You can also run them by hand in the console.

## Daily top-up in the cloud

`pipelines/topup.py` runs as a Lambda function every day (see the README in the project root for what it does). `topup.tf` creates:

| Resource | What it is |
|---|---|
| `aws_lambda_function.topup` | The function `mandimind-topup` (Python 3.12, 512 MB, 600 seconds). The code comes from `build/topup.zip` |
| `aws_iam_role.topup` | Its role. It may write files under `lake_recent/` and write its own log lines. It cannot read the bucket, delete anything, or touch `lake/` and `lake_curated/` |
| `aws_cloudwatch_log_group.topup` | The logs, kept for 30 days |
| `aws_scheduler_schedule.topup` | EventBridge Scheduler: every day at 06:00 India time (`topup_schedule`, `topup_timezone`). It does not retry: a retry would call the API 123 more times. The Lambda setting tries a failed run once more |
| `aws_sns_topic.alerts` and the email subscription | A topic and your `alert_email`. AWS sends a first email with a link "Confirm subscription": click it, or nothing arrives |
| `aws_cloudwatch_metric_alarm.topup_errors` | Sends the email when the function fails (an error, a timeout) |
| `aws_glue_catalog_table.weather_recent` (in `athena.tf`) | The files of `lake_recent/` as an Athena table, partitioned by day (`obs_date`) |

There is no alarm for "the function did not run at all". A CloudWatch alarm on missing data fires by mistake just after it is made. The dbt freshness test that is planned will catch a silent stop.

**Build the code first.** Terraform reads `build/topup.zip` and stops with an error when it is missing:

```bash
python infra/build_lambda.py     # from the project root; needs internet; takes a few seconds
cd infra
terraform validate
terraform plan                   # read it: it should add the new resources and change nothing else
terraform apply                  # type yes
```

No new provider is needed, so `terraform init` does not have to run again. Build the zip again after each change in `pipelines/`. `terraform plan` then shows the function as changed. The zip is the same, byte for byte, when the code did not change.

Start one run now and read the log (the commands are in `terraform output`):

```bash
terraform output topup_run_command
terraform output topup_logs_command
```

To pause the schedule (for example while the history backfill uses the API limit), set `topup_schedule_enabled = false` in `terraform.tfvars` and apply. To leave out a city that keeps failing, set `topup_exclude_cities = "pune"`.

Cost: by my estimate, one run a day uses about 4,500 GB-seconds of Lambda in a month. The always-free amount is much larger, as far as I know. Look at the Billing page after a week to confirm.

## Daily dbt run in GitHub Actions

`.github/workflows/dbt-daily.yml` runs `dbt build` on Athena every day at 07:00 India time, one hour after the top-up. The build runs the models and all data tests. The freshness test fails it when the top-up has stopped. When a run fails, GitHub sends you an email.

The job has **no stored AWS key**. `github_oidc.tf` creates:

| Resource | What it is |
|---|---|
| `aws_iam_openid_connect_provider.github` | The identity provider for GitHub. An account can have only one. If yours has one already, set `github_oidc_provider_arn` in `terraform.tfvars` and Terraform skips this |
| `aws_iam_role.github_dbt` | The role `mandimind-github-dbt`. Only a run of this repository on the `main` branch can assume it, and only for one hour. The repository is pinned by name and by the numeric owner and repository IDs that GitHub writes in the token (`github_repo`, `github_owner_id`, `github_repo_id`) |
| `aws_iam_role_policy.github_dbt` | What the role may do: run queries in the workgroup `mandimind`, read the curated and recent files, write tables only in the Glue database `mandimind_dbt` and files only under `dbt/` and `athena-results/`. It cannot change the source tables or read the raw lake |

**Setup, one time:**

```bash
cd infra
terraform validate
terraform plan        # read it: 3 resources to add (2 if the account already has the GitHub provider), nothing else changes
terraform apply       # type yes
terraform output -raw github_dbt_role_arn        # shows the role name. Do NOT paste it into chat or a file
```

Then, in GitHub, open the repository, **Settings**, **Secrets and variables**, **Actions**, **New repository secret**. Make two secrets:

| Secret name | Value |
|---|---|
| `AWS_DBT_ROLE_ARN` | the text that `terraform output -raw github_dbt_role_arn` printed |
| `LAKE_BUCKET` | the bucket name (`terraform output lake_bucket`) |

Both are secrets because the repository is public: the role name contains your account number, and GitHub hides secret values in the logs. Start the first run by hand: **Actions**, **dbt-daily**, **Run workflow**.

Notes:
- If the run stops at "Not authorized to perform sts:AssumeRoleWithWebIdentity", the token does not match the trust rule. The role's secret can be right and the rule wrong: on the first run GitHub sent `repo:Owner@<owner id>/Name@<repo id>:ref:refs/heads/main`, with numeric IDs, not the plain name. AWS does not show the reason in the job, but CloudTrail shows the `sub` that was refused (wait about 10 minutes): `aws cloudtrail lookup-events --region ap-southeast-2 --lookup-attributes AttributeKey=EventName,AttributeValue=AssumeRoleWithWebIdentity --max-results 5`, then read `userIdentity.userName` in the events. Put the IDs in `github_owner_id` and `github_repo_id` (or in `terraform.tfvars`) and apply again. The IDs of a public repository: `(Invoke-RestMethod https://api.github.com/repos/<owner>/<name>).id` and `.owner.id`.
- If it stops with "AccessDenied" and an action name, the role lacks that action. Add it to `github_dbt` in `github_oidc.tf` and apply again. The list was made from the calls that dbt-athena makes, but it has not been tested on a real run yet.
- GitHub may start a scheduled run some minutes late. GitHub also pauses scheduled workflows in a public repository after 60 days without any activity in it.

## Notes

- **Credentials.** The provider is pinned to 6.23.0 or newer: the first version that reads `aws login` credentials. The provider block has no `profile`, on purpose.
- **Budget.** A normal AWS budget subtracts credits. The free plan pays with credits, so `include_credit = false` is set and the budget watches the real usage.
- **State.** Terraform keeps its state in a local file (`terraform.tfstate`, git-ignored). Do not delete it while the resources exist.
- **Commit** `infra/.terraform.lock.hcl` after `terraform init`. It pins the provider versions. Do not commit `.terraform/`, `*.tfstate*` or `*.tfvars`.
