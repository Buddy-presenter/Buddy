variable "enable_langfuse_tracing" {
  type        = bool
  default     = false
  description = "Send content-free Langfuse traces of live decisions (#263). Reads the operator-created secret <env>/monitoring/langfuse with JSON keys public_key and secret_key."
}

# The operator creates and populates this secret; Terraform only reads it.
data "aws_secretsmanager_secret" "langfuse" {
  count = var.enable_langfuse_tracing ? 1 : 0
  name  = "${local.name}/monitoring/langfuse"
}

resource "aws_iam_role_policy" "langfuse_secret" {
  count = var.enable_langfuse_tracing ? 1 : 0
  role  = aws_iam_role.execution["api"].id
  policy = jsonencode({ Version = "2012-10-17", Statement = [
    { Effect = "Allow", Action = ["secretsmanager:GetSecretValue"], Resource = data.aws_secretsmanager_secret.langfuse[0].arn }
  ] })
}

locals {
  langfuse_secrets = var.enable_langfuse_tracing ? [
    { name = "BUDDY_LANGFUSE_PUBLIC_KEY", valueFrom = "${data.aws_secretsmanager_secret.langfuse[0].arn}:public_key::" },
    { name = "BUDDY_LANGFUSE_SECRET_KEY", valueFrom = "${data.aws_secretsmanager_secret.langfuse[0].arn}:secret_key::" },
  ] : []
}
