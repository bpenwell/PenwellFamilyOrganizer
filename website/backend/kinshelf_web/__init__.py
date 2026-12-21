"""Hand-Down Drive website backend: checkout, accounts and family invites.

The same code runs in AWS Lambda (behind CloudFront) and in website/dev_server.py on a laptop,
with mock payments and a mock mailbox. Standard library only, plus boto3 in Lambda.
"""
