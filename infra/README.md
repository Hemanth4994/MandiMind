# infra: the S3 bucket and Athena for the lake

Terraform code for one private S3 bucket in `ap-southeast-2` (encrypted, public access blocked, unfinished uploads removed after 7 days), an optional monthly cost alert, and Athena (`athena.tf`): a Glue database, two tables over the lake and a workgroup.

**Status:** the bucket and the budget are applied. `athena.tf` is new: its syntax is checked and a test compares its columns with the real Parquet files, but nobody has run `terraform validate` or `apply` on it yet.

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

`sql/athena/compare.sql` has the same three queries for both tables. Run them in the console and write down "Data scanned" and "Run time".

## Notes

- **Credentials.** The provider is pinned to 6.23.0 or newer: the first version that reads `aws login` credentials. The provider block has no `profile`, on purpose.
- **Budget.** A normal AWS budget subtracts credits. The free plan pays with credits, so `include_credit = false` is set and the budget watches the real usage.
- **State.** Terraform keeps its state in a local file (`terraform.tfstate`, git-ignored). Do not delete it while the resources exist.
- **Commit** `infra/.terraform.lock.hcl` after `terraform init`. It pins the provider versions. Do not commit `.terraform/`, `*.tfstate*` or `*.tfvars`.
