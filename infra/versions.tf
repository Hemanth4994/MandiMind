terraform {
  required_version = ">= 1.5.0"

  required_providers {
    aws = {
      source = "hashicorp/aws"
      # 6.23.0 is the first version that can read the credentials made by `aws login`.
      version = ">= 6.23.0, < 7.0.0"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.6"
    }
  }
}

# No `profile` here on purpose: with `aws login`, setting a profile makes Terraform fail
# with "No valid credential sources found". Terraform reads the default profile.
provider "aws" {
  region = var.region

  default_tags {
    tags = {
      Project   = "MandiMind"
      ManagedBy = "terraform"
    }
  }
}
