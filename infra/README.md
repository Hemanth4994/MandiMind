# infra: the S3 bucket for the lake

Terraform code for one private S3 bucket in `ap-southeast-2` (encrypted, public access blocked, unfinished uploads removed after 7 days) and an optional monthly cost alert.

**Status:** written and syntax-checked, not applied yet. Not run through `terraform validate` by its author: run that first.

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

## Notes

- **Credentials.** The provider is pinned to 6.23.0 or newer: the first version that reads `aws login` credentials. The provider block has no `profile`, on purpose.
- **Budget.** A normal AWS budget subtracts credits. The free plan pays with credits, so `include_credit = false` is set and the budget watches the real usage.
- **State.** Terraform keeps its state in a local file (`terraform.tfstate`, git-ignored). Do not delete it while the resources exist.
- **Commit** `infra/.terraform.lock.hcl` after `terraform init`. It pins the provider versions. Do not commit `.terraform/`, `*.tfstate*` or `*.tfvars`.
