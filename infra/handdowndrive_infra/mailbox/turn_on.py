"""Turns our SES receiving rules on. An AWS account has one active rule set per region, and CloudFormation can't switch it:
this does, but never in place of somebody else's (another product in the same account would stop getting its mail)."""


def handler(event, context, ses=None):
    if ses is None:
        import boto3
        ses = boto3.client("ses")
    ours = event["ResourceProperties"]["RuleSet"]
    active = (ses.describe_active_receipt_rule_set().get("Metadata") or {}).get("Name")
    if event["RequestType"] == "Delete":
        if active == ours:
            ses.set_active_receipt_rule_set()   # none
    elif active and active != ours:
        raise RuntimeError(f"This account already receives mail with the rule set {active}. Add our rule to that one instead.")
    else:
        ses.set_active_receipt_rule_set(RuleSetName=ours)
    return {"PhysicalResourceId": "mailbox-" + ours}
