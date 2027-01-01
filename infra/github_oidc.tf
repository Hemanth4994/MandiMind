# GitHub Actions runs `dbt build` on Athena every day (.github/workflows/dbt-daily.yml).
# It needs AWS access. It does NOT get a stored password or key. The way it works:
#   1. The job asks GitHub for a short-lived token that says "I am a run of repo <owner>/<repo> (with their numeric IDs) on branch main".
#   2. AWS checks the token against the GitHub identity provider below, and against the conditions in the role's trust policy.
#   3. If they match, AWS gives the job temporary credentials (one hour) for the role mandimind-github-dbt.
# A run from another repo, another branch or a pull request gets no access. Nothing secret sits in GitHub, except the role's
# name, which contains your account number (so the workflow reads it from a GitHub secret: see infra/README.md).

data "aws_caller_identity" "current" {}

locals {
  account_id = data.aws_caller_identity.current.account_id
  dbt_schema = "mandimind_dbt" # the Glue database where dbt builds its views and tables (dbt/profiles.yml)

  # GitHub writes the owner and the repository into the token together with their numeric IDs, for example
  # repo:Owner@123/Name@456:ref:refs/heads/main (CloudTrail showed this on the first run). The IDs never change, so a new
  # repository that later gets the same name cannot use the role. The condition compares the text exactly.
  github_owner   = split("/", var.github_repo)[0]
  github_name    = split("/", var.github_repo)[1]
  github_subject = "repo:${local.github_owner}@${var.github_owner_id}/${local.github_name}@${var.github_repo_id}:ref:refs/heads/main"

  glue_arn = "arn:aws:glue:${var.region}:${local.account_id}"
}

# One identity provider per account. If the account has one already (from another project), set
# github_oidc_provider_arn in terraform.tfvars and this resource is skipped.
resource "aws_iam_openid_connect_provider" "github" {
  count = var.github_oidc_provider_arn == "" ? 1 : 0

  url            = "https://token.actions.githubusercontent.com"
  client_id_list = ["sts.amazonaws.com"]
}

locals {
  github_provider_arn = coalesce(var.github_oidc_provider_arn, one(aws_iam_openid_connect_provider.github[*].arn))
}

data "aws_iam_policy_document" "github_assume" {
  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]

    principals {
      type        = "Federated"
      identifiers = [local.github_provider_arn]
    }

    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:aud"
      values   = ["sts.amazonaws.com"]
    }

    # Only runs on the main branch of this repository (a daily scheduled run is always on the default branch).
    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:sub"
      values   = [local.github_subject]
    }
  }
}

resource "aws_iam_role" "github_dbt" {
  name                 = "mandimind-github-dbt"
  description          = "Used by the daily GitHub Actions run of dbt build on Athena"
  assume_role_policy   = data.aws_iam_policy_document.github_assume.json
  max_session_duration = 3600
}

# What `dbt build` needs, and no more. The list comes from the calls that dbt-athena makes (its source code):
# - it may READ the curated and the recent layer, and it may NOT change the source tables or the raw lake
# - it may WRITE only the Glue database mandimind_dbt, and only the folders dbt/ and athena-results/ of the bucket
# Nothing else: no IAM, no Lambda, no Terraform state, no other bucket.
data "aws_iam_policy_document" "github_dbt" {
  statement {
    sid = "RunQueriesInTheWorkgroup"
    actions = [
      "athena:StartQueryExecution",
      "athena:StopQueryExecution",
      "athena:GetQueryExecution",
      "athena:GetQueryResults",
      "athena:BatchGetQueryExecution",
      "athena:GetWorkGroup",
    ]
    resources = [aws_athena_workgroup.lake.arn]
  }

  statement {
    sid = "ReadTheCatalogInAthena"
    actions = [
      "athena:GetDataCatalog",
      "athena:GetDatabase",
      "athena:GetTableMetadata",
      "athena:ListDatabases",
      "athena:ListTableMetadata",
    ]
    resources = ["arn:aws:athena:${var.region}:${local.account_id}:datacatalog/AwsDataCatalog"]
  }

  statement {
    sid = "ReadGlue"
    actions = [
      "glue:GetDatabase",
      "glue:GetDatabases",
      "glue:GetTable",
      "glue:GetTables",
      "glue:GetTableVersion",
      "glue:GetTableVersions",
      "glue:GetPartition",
      "glue:GetPartitions",
      "glue:BatchGetPartition",
    ]
    resources = [
      "${local.glue_arn}:catalog",
      "${local.glue_arn}:database/*",
      "${local.glue_arn}:table/${aws_glue_catalog_database.lake.name}/*",
      "${local.glue_arn}:table/${local.dbt_schema}/*",
    ]
  }

  statement {
    sid = "WriteOnlyTheDbtDatabase"
    actions = [
      "glue:CreateDatabase",
      "glue:CreateTable",
      "glue:UpdateTable",
      "glue:DeleteTable",
      "glue:DeleteTableVersion",
      "glue:BatchDeleteTable",
      "glue:BatchDeleteTableVersion",
      "glue:CreatePartition",
      "glue:BatchCreatePartition",
      "glue:BatchDeletePartition",
    ]
    resources = [
      "${local.glue_arn}:catalog",
      "${local.glue_arn}:database/${local.dbt_schema}",
      "${local.glue_arn}:table/${local.dbt_schema}/*",
    ]
  }

  statement {
    sid       = "FindTheBucket"
    actions   = ["s3:GetBucketLocation"]
    resources = [aws_s3_bucket.lake.arn]
  }

  statement {
    sid       = "ListOnlyTheFoldersThatDbtUses"
    actions   = ["s3:ListBucket", "s3:ListBucketMultipartUploads"]
    resources = [aws_s3_bucket.lake.arn]

    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values = [
        "lake_curated/*",
        "lake_recent/*",
        "dbt/*",
        "athena-results/*",
      ]
    }
  }

  statement {
    sid     = "ReadTheCuratedAndRecentFiles"
    actions = ["s3:GetObject"]
    resources = [
      "${aws_s3_bucket.lake.arn}/lake_curated/*",
      "${aws_s3_bucket.lake.arn}/lake_recent/*",
    ]
  }

  statement {
    sid = "WriteDbtTablesAndQueryResults"
    actions = [
      "s3:GetObject",
      "s3:PutObject",
      "s3:DeleteObject",
      "s3:AbortMultipartUpload",
      "s3:ListMultipartUploadParts",
    ]
    resources = [
      "${aws_s3_bucket.lake.arn}/dbt/*",
      "${aws_s3_bucket.lake.arn}/athena-results/*",
    ]
  }
}

resource "aws_iam_role_policy" "github_dbt" {
  name   = "dbt-build-on-athena"
  role   = aws_iam_role.github_dbt.id
  policy = data.aws_iam_policy_document.github_dbt.json
}
