# Keys are encrypted before SQL writes, bound to the authenticated owner and provider.
resource "aws_iam_role_policy" "personal_provider_keys" {
  for_each = toset(["api", "worker"])
  name     = "${local.name}-${each.key}-personal-provider-keys"
  role     = aws_iam_role.task[each.key].id
  policy = jsonencode({ Version = "2012-10-17", Statement = [
    {
      Effect   = "Allow"
      Action   = each.key == "api" ? ["kms:Encrypt", "kms:Decrypt"] : ["kms:Decrypt"]
      Resource = aws_kms_key.data.arn
      Condition = { StringEquals = {
        "kms:EncryptionContext:purpose" = "buddy-personal-provider"
      } }
    }
  ] })
}
