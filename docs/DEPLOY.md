# Deploying Inspectra to EC2 from GitHub

Every push to `main` that touches the app runs `.github/workflows/deploy.yml`:

1. **Tests:** backend `pytest`, dashboard lint and `node --test`.
2. **Package:** `git archive` of the backend and of the dashboard (same files
   as the manual deploy), plus `deploy/ec2-deploy.sh`.
3. **Sign in to AWS with OIDC:** GitHub gets short-lived credentials for one
   IAM role. No AWS keys and no SSH key are stored in GitHub.
4. **Upload** the packages to an S3 bucket, then ask **AWS Systems Manager**
   (Run Command) to run `deploy/ec2-deploy.sh` on the instance as root. SSH
   stays limited to your own IP; no inbound port is opened.
5. **On the instance** the script deploys only what changed (backend,
   frontend or both), waits while an inspection is running, builds the new
   release next to the live one, points the services' existing systemd
   override lines at it, runs the health checks and rolls back by itself
   if they fail. Details are at the top of `deploy/ec2-deploy.sh`.

You can also run it by hand: **Actions → Deploy to EC2 → Run workflow**
(choose `auto`, `backend`, `frontend` or `both`).

Your laptop is needed only for the one-time setup below. After that,
deploys run from GitHub whenever code is merged into `main`.

Everything here fits the AWS free tier: Run Command and OIDC cost nothing,
the release packages are about 35 MB each and the bucket deletes them after
7 days. GitHub Actions minutes are free for public repositories.

## What stays as it is

- **Manual SSH deploy:** keeps working. The automatic deploy edits the same
  `WorkingDirectory` (and, when `requirements.txt` changes, the virtualenv
  path in `ExecStart`) lines in your existing override files that you edit
  by hand. It adds no new systemd files. Whatever is live when it runs,
  including a release you deployed by hand, becomes the "previous" release
  it keeps and rolls back to. A copy of each unit file it edits is kept in
  `/home/ubuntu/inspectra/deploy-state/systemd-backup/`.
- **One lock for both:** the automatic deploy holds
  `/home/ubuntu/inspectra/deploy.lock` while it runs. Take the same lock
  for a manual deploy (see "Deploying by hand" below) so the two never
  overlap. An automatic deploy waits up to 30 minutes for a manual one
  to finish, then stops without changing anything.
- **Not touched:** Nginx, environment variables, `/home/ubuntu/inspectra/storage`,
  DynamoDB, S3 data, IoT Core and MQTT settings, the security group and SSH.
- **IAM:** setup creates one new role for GitHub, capped by a permissions
  boundary (`inspectra-deploy-boundary`), and adds one AWS-managed policy
  (`AmazonSSMManagedInstanceCore`) to the instance's existing role.
  Nothing is removed from any existing role or user, and the temporary
  setup policy expires by itself.

## One-time setup from Windows PowerShell

These commands use the AWS CLI already configured on your laptop. Run them
in one PowerShell window, top to bottom, so the names from step 1 carry on.
Each block prints what it did. The first block sets PowerShell to stop at
the first failed command, so a later command never runs on top of a
failure. After fixing a failure, run the failed block again from the
command that failed; commands before it already succeeded and some (such
as creating the role) cannot be repeated.

### 0. Temporary setup permissions

The setup needs a few IAM, S3, EC2 and Systems Manager permissions for one
day only. Give them to the IAM user that runs the setup (here
`inspectra-sid`) as a policy that stops working by itself at a set time;
no permanent administrator access is needed. It is a customer-managed
policy rather than an inline one because IAM limits a user's inline
policies to 2,048 characters, and this one is longer.

1. Fill in the placeholders in the policy below:
   - `ACCOUNT_ID`: your 12-digit AWS account ID (top right of the console).
   - `INSTANCE_ROLE_NAME` and `INSTANCE_PROFILE_NAME`: on the EC2 console,
     open the instance, **Security** tab, **IAM Role**. The role page shows
     the instance profile ARN; its last part is the profile name (often the
     same as the role name).
   - `2026-12-20T18:30:00Z` (every statement): when the permissions stop
     working, in UTC. This is midnight on Dec 21 in India time; change it
     if you need longer.
2. Sign in to the AWS console with an identity that can manage IAM, then
   **IAM → Policies → Create policy → JSON**, paste the policy, **Next**,
   name it `inspectra-setup-temporary`, **Create policy**.
3. **IAM → Users → inspectra-sid → Add permissions → Add permissions →
   Attach policies directly**, tick `inspectra-setup-temporary`, **Next**,
   **Add permissions**.
4. When the setup is done (after step 5), delete it: **IAM → Policies →
   inspectra-setup-temporary → Delete** (this also detaches it). It stops
   working at the expiry time either way.

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {"Sid": "CheckOwnPermissions", "Effect": "Allow", "Action": "iam:SimulatePrincipalPolicy", "Resource": "arn:aws:iam::ACCOUNT_ID:user/inspectra-sid", "Condition": {"DateLessThan": {"aws:CurrentTime": "2026-12-20T18:30:00Z"}}},
    {"Sid": "ListOnlyAllowsStar", "Effect": "Allow", "Action": ["iam:ListOpenIDConnectProviders", "ec2:DescribeInstances", "ssm:DescribeInstanceInformation"], "Resource": "*", "Condition": {"DateLessThan": {"aws:CurrentTime": "2026-12-20T18:30:00Z"}}},
    {"Sid": "GitHubOidcProvider", "Effect": "Allow", "Action": ["iam:GetOpenIDConnectProvider", "iam:CreateOpenIDConnectProvider"], "Resource": "arn:aws:iam::ACCOUNT_ID:oidc-provider/token.actions.githubusercontent.com", "Condition": {"DateLessThan": {"aws:CurrentTime": "2026-12-20T18:30:00Z"}}},
    {"Sid": "ReadBoundaryPolicy", "Effect": "Allow", "Action": ["iam:GetPolicy", "iam:GetPolicyVersion"], "Resource": "arn:aws:iam::ACCOUNT_ID:policy/inspectra-deploy-boundary", "Condition": {"DateLessThan": {"aws:CurrentTime": "2026-12-20T18:30:00Z"}}},
    {"Sid": "DeployRoleOnlyWithBoundary", "Effect": "Allow", "Action": ["iam:CreateRole", "iam:PutRolePolicy"], "Resource": "arn:aws:iam::ACCOUNT_ID:role/inspectra-github-deploy", "Condition": {"DateLessThan": {"aws:CurrentTime": "2026-12-20T18:30:00Z"}, "StringEquals": {"iam:PermissionsBoundary": "arn:aws:iam::ACCOUNT_ID:policy/inspectra-deploy-boundary"}}},
    {"Sid": "ReadDeployRole", "Effect": "Allow", "Action": ["iam:GetRole", "iam:GetRolePolicy"], "Resource": "arn:aws:iam::ACCOUNT_ID:role/inspectra-github-deploy", "Condition": {"DateLessThan": {"aws:CurrentTime": "2026-12-20T18:30:00Z"}}},
    {"Sid": "ReadInstanceProfile", "Effect": "Allow", "Action": "iam:GetInstanceProfile", "Resource": "arn:aws:iam::ACCOUNT_ID:instance-profile/INSTANCE_PROFILE_NAME", "Condition": {"DateLessThan": {"aws:CurrentTime": "2026-12-20T18:30:00Z"}}},
    {"Sid": "AddSsmPolicyToInstanceRoleOnly", "Effect": "Allow", "Action": "iam:AttachRolePolicy", "Resource": "arn:aws:iam::ACCOUNT_ID:role/INSTANCE_ROLE_NAME", "Condition": {"DateLessThan": {"aws:CurrentTime": "2026-12-20T18:30:00Z"}, "ArnEquals": {"iam:PolicyARN": "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"}}},
    {"Sid": "ReleaseBucket", "Effect": "Allow", "Action": ["s3:CreateBucket", "s3:PutBucketPublicAccessBlock", "s3:PutLifecycleConfiguration"], "Resource": "arn:aws:s3:::inspectra-deploy-ACCOUNT_ID", "Condition": {"DateLessThan": {"aws:CurrentTime": "2026-12-20T18:30:00Z"}}}
  ]
}
```

The policy allows only: checking your own permissions; listing OIDC
providers, EC2 instances and Systems Manager instances (these list calls
cannot be limited to one resource); creating the GitHub OIDC provider;
reading (not creating or changing) the `inspectra-deploy-boundary`
policy; creating the `inspectra-github-deploy` role and writing its inline policy, both only
when that boundary is attached; reading the instance profile; attaching
`AmazonSSMManagedInstanceCore`, and no other policy, to the instance's
existing role; and creating the one release bucket with its public-access
block and cleanup rule. It does not allow creating any IAM policy,
changing or removing a permissions boundary, editing the boundary policy,
or deleting anything. So the setup user cannot define its own permissions
ceiling: an administrator creates the boundary first (step 0b).

### 0b. An administrator creates the permissions boundary

The permissions boundary is the most the GitHub deploy role can ever do.
An administrator creates it once, separately, so the setup user (who only
gets the temporary policy above) cannot write its own ceiling.

1. Replace `ACCOUNT_ID` (twice) and `INSTANCE_ID` in the policy below.
2. Signed in to the AWS console as an administrator: **IAM → Policies →
   Create policy → JSON**, paste it, **Next**, name it exactly
   `inspectra-deploy-boundary`, description "Most the Inspectra GitHub
   deploy role can ever do", **Create policy**.
3. Do not attach it to anyone. Step 2 uses it as the deploy role's
   permissions boundary.

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "ReleasePackages",
      "Effect": "Allow",
      "Action": [
        "s3:PutObject",
        "s3:GetObject"
      ],
      "Resource": "arn:aws:s3:::inspectra-deploy-ACCOUNT_ID/releases/*"
    },
    {
      "Sid": "RunDeployOnInstance",
      "Effect": "Allow",
      "Action": "ssm:SendCommand",
      "Resource": [
        "arn:aws:ec2:ap-south-1:ACCOUNT_ID:instance/INSTANCE_ID",
        "arn:aws:ssm:ap-south-1::document/AWS-RunShellScript"
      ]
    },
    {
      "Sid": "ReadDeployStatus",
      "Effect": "Allow",
      "Action": [
        "ssm:GetCommandInvocation",
        "ssm:DescribeInstanceInformation"
      ],
      "Resource": "*"
    }
  ]
}
```

### 1. Names and permission check

Replace the instance ID, role and profile names first.

```powershell
# Stop at the first error, including a failed AWS CLI or ssh command.
$ErrorActionPreference = "Stop"
$PSNativeCommandUseErrorActionPreference = $true   # PowerShell 7.3 and later
function Invoke-Aws {
  $out = & aws @args
  if ($LASTEXITCODE -ne 0) { throw "aws $($args -join ' ') failed (exit code $LASTEXITCODE). Fix it, then run this block again." }
  $out
}

$Region     = "ap-south-1"
$InstanceId = "i-0123456789abcdef0"      # your EC2 instance ID
# GitHub's ID-based subject for this repository: owner@owner-id/repo@repo-id
$RepoSub    = "SiddharthSingh00769@144914078/Inspectra@1483756825"
$RoleName   = "inspectra-github-deploy"

$AccountId = Invoke-Aws sts get-caller-identity --query Account --output text
$MyArn     = Invoke-Aws sts get-caller-identity --query Arn --output text
$Bucket    = "inspectra-deploy-$AccountId"
"Signed in as $MyArn in account $AccountId"

$InstanceRole    = "your-instance-role-name"       # INSTANCE_ROLE_NAME in the policy
$InstanceProfile = "your-instance-profile-name"    # INSTANCE_PROFILE_NAME in the policy
$UserArn     = "arn:aws:iam::${AccountId}:user/inspectra-sid"
$BoundaryArn = "arn:aws:iam::${AccountId}:policy/inspectra-deploy-boundary"
$Now         = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")

function Test-Perm($Actions, $Resource, $ExtraContext) {
  $ctx = @("ContextKeyName=aws:CurrentTime,ContextKeyValues=$Now,ContextKeyType=date")
  if ($ExtraContext) { $ctx += $ExtraContext }
  $cmd = @("iam", "simulate-principal-policy", "--policy-source-arn", $UserArn, "--action-names") + $Actions +
         @("--resource-arns", $Resource, "--context-entries") + $ctx +
         @("--query", "EvaluationResults[].[EvalActionName,EvalDecision]", "--output", "text")
  Invoke-Aws @cmd
}

Test-Perm @("iam:SimulatePrincipalPolicy") $UserArn
Test-Perm @("iam:ListOpenIDConnectProviders","ec2:DescribeInstances","ssm:DescribeInstanceInformation") "*"
Test-Perm @("iam:GetOpenIDConnectProvider","iam:CreateOpenIDConnectProvider") "arn:aws:iam::${AccountId}:oidc-provider/token.actions.githubusercontent.com"
Test-Perm @("iam:GetPolicy","iam:GetPolicyVersion") $BoundaryArn
Test-Perm @("iam:CreateRole","iam:PutRolePolicy") "arn:aws:iam::${AccountId}:role/$RoleName" `
  @("ContextKeyName=iam:PermissionsBoundary,ContextKeyValues=$BoundaryArn,ContextKeyType=string")
Test-Perm @("iam:GetRole","iam:GetRolePolicy") "arn:aws:iam::${AccountId}:role/$RoleName"
Test-Perm @("iam:GetInstanceProfile") "arn:aws:iam::${AccountId}:instance-profile/$InstanceProfile"
Test-Perm @("iam:AttachRolePolicy") "arn:aws:iam::${AccountId}:role/$InstanceRole" `
  @("ContextKeyName=iam:PolicyARN,ContextKeyValues=arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore,ContextKeyType=string")
Test-Perm @("s3:CreateBucket","s3:PutBucketPublicAccessBlock","s3:PutLifecycleConfiguration") "arn:aws:s3:::$Bucket"

# These two should say implicitDeny: the role cannot be created without the
# boundary, and the setup user cannot create or replace the boundary policy.
"Expect implicitDeny for the next two lines:"
Test-Perm @("iam:CreateRole") "arn:aws:iam::${AccountId}:role/$RoleName"
Test-Perm @("iam:CreatePolicy","iam:CreatePolicyVersion") $BoundaryArn
```

Every line should end in `allowed`, except the last three, which should
end in `implicitDeny`: they show the deploy role cannot be created without
its boundary and the setup user cannot create or change the boundary
policy. Each check uses the exact resource, the current time and, where
the policy has one, the condition value (`iam:PermissionsBoundary`,
`iam:PolicyARN`). If another line says `implicitDeny`, compare that
resource name with the policy before going on.

### 2. GitHub sign-in, release bucket and deploy role

```powershell
# GitHub's OIDC identity provider (once per AWS account).
$OidcArn  = "arn:aws:iam::${AccountId}:oidc-provider/token.actions.githubusercontent.com"
$Existing = Invoke-Aws iam list-open-id-connect-providers --query "OpenIDConnectProviderList[].Arn" --output text
if ("$Existing" -like "*$OidcArn*") {
  "GitHub OIDC provider already exists"
} else {
  Invoke-Aws iam create-open-id-connect-provider --url https://token.actions.githubusercontent.com `
    --client-id-list sts.amazonaws.com
}
# If the CLI asks for a thumbprint, run the create command again with:
#   --thumbprint-list 6938fd4d98bab03faadb97b34396831e3780aea1

# Private bucket for release packages, deleted after 7 days.
Invoke-Aws s3api create-bucket --bucket $Bucket --region $Region `
  --create-bucket-configuration LocationConstraint=$Region
Invoke-Aws s3api put-public-access-block --bucket $Bucket --region $Region `
  --public-access-block-configuration "BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true"
@'
{"Rules":[{"ID":"expire-releases","Status":"Enabled","Filter":{"Prefix":"releases/"},"Expiration":{"Days":7}}]}
'@ | Set-Content -Encoding ascii lifecycle.json
Invoke-Aws s3api put-bucket-lifecycle-configuration --bucket $Bucket --region $Region `
  --lifecycle-configuration file://lifecycle.json

# Role that only workflows on this repository's main branch can use.
@"
{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Principal": {"Federated": "$OidcArn"},
    "Action": "sts:AssumeRoleWithWebIdentity",
    "Condition": {"StringEquals": {
      "token.actions.githubusercontent.com:aud": "sts.amazonaws.com",
      "token.actions.githubusercontent.com:sub": "repo:${RepoSub}:ref:refs/heads/main"
    }}
  }]
}
"@ | Set-Content -Encoding ascii trust.json
# What the role may do: write and read release packages, run a command on
# this one instance with the standard shell document, and read the result.
# It matches the permissions boundary from step 0b.
@"
{
  "Version": "2012-10-17",
  "Statement": [
    {"Sid": "ReleasePackages", "Effect": "Allow",
     "Action": ["s3:PutObject", "s3:GetObject"],
     "Resource": "arn:aws:s3:::$Bucket/releases/*"},
    {"Sid": "RunDeployOnInstance", "Effect": "Allow",
     "Action": "ssm:SendCommand",
     "Resource": ["arn:aws:ec2:${Region}:${AccountId}:instance/$InstanceId",
                  "arn:aws:ssm:${Region}::document/AWS-RunShellScript"]},
    {"Sid": "ReadDeployStatus", "Effect": "Allow",
     "Action": ["ssm:GetCommandInvocation", "ssm:DescribeInstanceInformation"],
     "Resource": "*"}
  ]
}
"@ | Set-Content -Encoding ascii permissions.json

# The boundary the administrator created in step 0b. Check that it shows
# the same three statements as permissions.json above before going on.
$BoundaryVersion = Invoke-Aws iam get-policy --policy-arn $BoundaryArn `
  --query Policy.DefaultVersionId --output text
Invoke-Aws iam get-policy-version --policy-arn $BoundaryArn --version-id $BoundaryVersion `
  --query PolicyVersion.Document --output json

Invoke-Aws iam create-role --role-name $RoleName --assume-role-policy-document file://trust.json `
  --permissions-boundary $BoundaryArn
Invoke-Aws iam put-role-policy --role-name $RoleName --policy-name inspectra-deploy `
  --policy-document file://permissions.json
```

The role trusts exactly `repo:SiddharthSingh00769@144914078/Inspectra@1483756825:ref:refs/heads/main`.
GitHub gives repositories created after July 15, 2026 an immutable subject
that adds the owner and repository IDs (`repo:OWNER@OWNER-ID/REPO@REPO-ID:ref:refs/heads/BRANCH`),
and this repository was created on Dec 4, 2026. The IDs come from GitHub's
API (owner 144914078, repository 1483756825). Because the IDs are part of
the subject, a different repository that later takes the same name cannot
use the role. If you rename or transfer the repository, update the names in
this condition. Source: GitHub's OpenID Connect reference,
https://docs.github.com/actions/reference/openid-connect-reference

Because of the boundary, even if someone later adds a broader policy to
`inspectra-github-deploy`, it still cannot do more than the four
permissions above.

### 3. Let Systems Manager reach the instance

This adds one AWS-managed policy to the instance's existing IAM role and
changes nothing else in it.

```powershell
$ProfileArn = Invoke-Aws ec2 describe-instances --instance-ids $InstanceId --region $Region `
  --query "Reservations[0].Instances[0].IamInstanceProfile.Arn" --output text
$ProfileName  = $ProfileArn.Split('/')[-1]
$InstanceRole = Invoke-Aws iam get-instance-profile --instance-profile-name $ProfileName `
  --query "InstanceProfile.Roles[0].RoleName" --output text
"Instance role: $InstanceRole"
Invoke-Aws iam attach-role-policy --role-name $InstanceRole `
  --policy-arn arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore
```

If `$ProfileArn` prints `None`, the instance has no IAM role attached. The
printed instance role should be the `INSTANCE_ROLE_NAME` in your temporary
policy; if it is not, the attach command is refused.

### 4. Check the instance over SSH, as today

Use the same key and Elastic IP as your manual deploy. The commands run
on the instance under `set -euo pipefail`, so the first one that fails
stops the rest, and PowerShell then stops too.

```powershell
$KeyPath = "C:\path\to\your-key.pem"     # your existing SSH key
$Ec2Host = "your-elastic-ip"
# One line, sent to "bash -s" on the instance. The # at the end keeps the
# line ending Windows adds out of the last command.
$Remote = 'set -euo pipefail; sudo snap restart amazon-ssm-agent; echo "ok: SSM agent restarted"; sudo snap services amazon-ssm-agent | grep -q " active"; echo "ok: SSM agent running"; /opt/nodejs/bin/node --version; echo "ok: Node found"; python3.11 -c "import venv, ensurepip"; echo "ok: python3.11 can make virtualenvs"; command -v flock > /dev/null; echo "ok: flock found"; command -v curl > /dev/null; echo "ok: curl found"; command -v runuser > /dev/null; echo "ok: runuser found"; free_mb=$(df -Pm /home/ubuntu/inspectra | awk "NR==2 {print \$4}"); test "$free_mb" -ge 2048; echo "ok: $free_mb MB free" #'
$Remote | ssh -i $KeyPath "ubuntu@$Ec2Host" "bash -s"
if ($LASTEXITCODE -ne 0) { throw "The instance check stopped at the first failed command above (exit code $LASTEXITCODE)." }
```

Each check prints `ok: ...` when it passes. If it stops:

- at the SSM agent: the agent (included in Ubuntu AMIs as a snap) is
  missing; run `sudo snap install amazon-ssm-agent --classic` on the
  instance, then run this block again;
- at Node: Node is not at `/opt/nodejs/bin`; set `NODE_BIN_DIR` in
  `/home/ubuntu/inspectra/deploy.env` (see below);
- at python3.11: run `sudo apt install python3.11-venv` (needed only when
  `requirements.txt` changes, but checked now so a later deploy does not
  fail);
- at free space: free at least 2 GB under `/home/ubuntu/inspectra`.

Then, back on the laptop, the instance should show `Online` within a few
minutes:

```powershell
Invoke-Aws ssm describe-instance-information --region $Region `
  --query "InstanceInformationList[].[InstanceId,PingStatus]" --output table
```

The instance needs outbound HTTPS, which the default security group
allows. No inbound rule changes are needed.

### 5. GitHub repository variables

Print the values:

```powershell
"AWS_DEPLOY_ROLE_ARN = arn:aws:iam::${AccountId}:role/$RoleName"
"DEPLOY_S3_BUCKET    = $Bucket"
"EC2_INSTANCE_ID     = $InstanceId"
```

In GitHub: **Settings → Secrets and variables → Actions → Variables →
New repository variable**, and add those three. They are not secrets; no
secrets are needed. `AWS_REGION` is optional and defaults to `ap-south-1`.

You can delete `lifecycle.json`, `trust.json` and `permissions.json`
afterwards, and now delete the temporary setup policy (step 0, point 4).
GitHub deploys keep working without it and without your laptop.

### 6. First deploy

Merge the pull request (that starts a deploy), or run **Actions → Deploy to
EC2 → Run workflow** with `both`. The first run builds both parts, because
it has no record of what is live yet. It creates
`/home/ubuntu/inspectra/updates/main-<commit>/app`, copies over server-only
files from the live release (`config/camera_calibration.yaml`, `.env`,
`inspection/references/`), reuses the live virtualenv when it already
satisfies `requirements.txt`, builds the dashboard, switches and checks.
Later runs deploy only the part that changed.

## Settings that only the instance knows

The script's defaults match the current setup. To change one, put it in
`/home/ubuntu/inspectra/deploy.env` (read as root by the script), for
example:

```bash
NODE_BIN_DIR=/opt/nodejs/bin
PYTHON_BIN=python3.11
BACKEND_SERVICE=inspectra-backend
FRONTEND_SERVICE=inspectra-frontend
NGINX_CHECK_PATHS="/overview /boards /inspections?limit=1"
MIN_FREE_MB_FRONTEND=2048
BUSY_WAIT_SECONDS=600
RECEIVING_WINDOW_MINUTES=15
BATCH_STALL_SECONDS=300
LOCK_WAIT_SECONDS=1800
HEALTH_TIMEOUT_SECONDS=180
```

The full list is at the top of `deploy/ec2-deploy.sh`.

## While an inspection is running

Before restarting the backend the script waits up to 10 minutes while any
of these is true, then stops without changing anything. It fails safe: if
the backend or any of these endpoints cannot be read or returns an error,
that counts as busy too. It reads every inspection, page by page, not only
the newest ones.

- `/health` shows record changes not yet saved to DynamoDB
  (`unsaved_changes`), which exist only in memory;
- `/photo-progress/live/current` shows a photo being processed or its
  result image being uploaded;
- a recent inspection has status `inspecting`;
- an inspection created in the last 15 minutes still has status
  `receiving` (its region photos are being uploaded). Older `receiving`
  inspections are treated as abandoned, and the deploy log lists them;
- `/photo-progress/batches/current` shows a browser photo batch that is not
  complete and is still moving. A batch whose count has not changed for 5
  minutes, with nothing else running, is treated as stopped, because a
  photo that fails or is not identified never completes its batch.

Run the workflow again later, or tick **skip busy check** (for example
when the backend is down and this deploy is the fix). The limits can
be changed in `deploy.env` (`RECEIVING_WINDOW_MINUTES`,
`BATCH_STALL_SECONDS`, `BUSY_WAIT_SECONDS`).

Not waited on: S3 uploads that failed and wait for a retry
(`pending_files`), because their keys are saved in the records and the
files stay in the local storage folder, so the backend retries them after
the restart; and identifications (overview sweeps), because the backend
has no endpoint that lists them.

## If a deploy fails

Nothing is switched until the new release has built and passed its checks
(imports, ONNX model, dashboard build). From the first edit of an override
file on, any failure (editing a unit file, `daemon-reload`, restarting a
service or a health check) rolls back by itself: the script copies the
unit files back, runs `daemon-reload`, restarts the previous release and
checks it. The workflow run is then marked failed, with the instance's
output in its log.

## Deploying by hand

Your manual SSH deploy works as before. To keep it from overlapping with an
automatic deploy, run it inside a shell that holds the same deploy lock
(`/home/ubuntu/inspectra/deploy.lock`). Every automatic deploy installs a
small helper for that at `/home/ubuntu/inspectra/deploy-lock`:

```bash
/home/ubuntu/inspectra/deploy-lock
# "Holding the deploy lock..." then a shell opens:
# ... your usual manual deploy steps ...
exit   # releases the lock
```

Or for a single command: `/home/ubuntu/inspectra/deploy-lock sudo systemctl restart inspectra-backend`.
If an automatic deploy is running, the helper says so and waits for it to
finish. While you hold the lock, an automatic deploy waits up to 30
minutes, then stops without changing anything.

Before the first automatic deploy the helper does not exist yet; this one
line takes the same lock:

```bash
flock /home/ubuntu/inspectra/deploy.lock bash
```

## Rolling back by hand

Deploy the older release the way you do today: point `WorkingDirectory`
in the override file at it and restart. The previous release's path is in
`/home/ubuntu/inspectra/deploy-state/previous-backend` and
`previous-frontend` (and `previous-venv`). Or copy back the unit files from
the newest folder in `deploy-state/systemd-backup/`, then run
`sudo systemctl daemon-reload` and restart. `deploy-state/history.log`
lists every deploy. The next automatic run notices that a different
release is live and deploys `main` again.

## Disk space

Each automatic deploy keeps only the live release and the previous one.
After a successful deploy it removes older releases and virtualenvs that it
made itself (they carry a `.deployed-by-github` file), so its own releases
stay at two, plus a third while a deploy is building. It drops the
dashboard's build cache (`.next/cache`) from each release, and it reuses
the virtualenv when `requirements.txt` has not changed.

It never removes a folder you made by hand, so a manual deploy is never
pulled out from under you. Folders from manual deploys stay until you
delete them. Before deleting one, check that it is not live, not in
`deploy-state/previous-*`, not the target of a `storage` link, and holds
no `.env`, model or storage data you still need. A deploy that changes the
dashboard needs 2,048 MB free and stops before changing anything if there
is less (`MIN_FREE_MB_FRONTEND` in `deploy.env`).

## Turning it off

- Stop deploys: disable the workflow under **Actions**, or delete the three
  repository variables (runs then fail at the first step).
- In AWS: delete the `inspectra-github-deploy` role, the
  `inspectra-deploy-boundary` policy and the bucket, and detach
  `AmazonSSMManagedInstanceCore` from the instance role.

Your systemd files keep pointing at the last deployed release, and your
manual deploy carries on from there.

## Who can run code on the instance

Systems Manager runs `deploy/ec2-deploy.sh` on the instance as **root**,
through AWS's `AWS-RunShellScript` document. The deploy role can only run
commands on this one instance and cannot read or change anything else in
AWS, but on that instance a command runs with full root rights. So anyone
who can get code onto `main` can run any command as root on the EC2
(through the workflow file, the deploy script, or code the deploy builds
and starts). That is the same trust you give your laptop and SSH key
today; it moves to whoever can change `main`.

To keep that to you, set these in GitHub under **Settings → Branches →
Add branch ruleset** (or **Branch protection rules**) for `main`:

- **Require a pull request before merging.** Nobody, including you, pushes
  straight to `main`; every change shows up as a pull request first.
- **Require status checks to pass:** pick the **Tests** check (the
  workflow runs it on every pull request).
- **Block force pushes** and **restrict deletions**, so history and the
  branch cannot be rewritten or removed.
- **Keep the collaborator list short** (**Settings → Collaborators**). On
  a personal repository only you and the collaborators you add can push,
  so each collaborator can reach root on the instance through `main`.
- **Require approvals** only once someone else can review: GitHub does not
  let you approve your own pull request, so on a one-person repository
  this blocks every merge. With a second maintainer, require one approval
  and add a `.github/CODEOWNERS` file such as
  `/.github/ @SiddharthSingh00769` and `/deploy/ @SiddharthSingh00769`,
  with **Require review from Code Owners** on.
- Keep **Settings → Actions → General → Fork pull request workflows**
  at its default (approval required for outside contributors). Pull
  requests from forks never get AWS access: the role only trusts runs on
  `main` of this repository.

Optional, for a deliberate click before each deploy: create a GitHub
environment (**Settings → Environments → New environment**, for example
`production`) with **Required reviewers** set to you, and add
`environment: production` to the `deploy` job. Environments with required
reviewers are free on public repositories. This changes the subject GitHub
sends to `repo:SiddharthSingh00769@144914078/Inspectra@1483756825:environment:production`,
so the role's trust condition must be changed to that value at the same
time, or deploys are refused.

## Appendix: the same setup from a Linux shell or AWS CloudShell

Steps 1 to 3 in bash. Steps 0, 0b and 4 to 6 are the same as above.

#### Administrator: the permissions boundary

Run by an administrator, once, before the setup user's steps (or create it
in the console as step 0b describes):

```bash
set -euo pipefail
ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
INSTANCE_ID=i-0123456789abcdef0   # your EC2 instance ID
cat > boundary.json <<EOF
{
  "Version": "2012-10-17",
  "Statement": [
    {"Sid": "ReleasePackages", "Effect": "Allow", "Action": ["s3:PutObject", "s3:GetObject"],
     "Resource": "arn:aws:s3:::inspectra-deploy-$ACCOUNT_ID/releases/*"},
    {"Sid": "RunDeployOnInstance", "Effect": "Allow", "Action": "ssm:SendCommand",
     "Resource": ["arn:aws:ec2:ap-south-1:$ACCOUNT_ID:instance/$INSTANCE_ID",
                  "arn:aws:ssm:ap-south-1::document/AWS-RunShellScript"]},
    {"Sid": "ReadDeployStatus", "Effect": "Allow",
     "Action": ["ssm:GetCommandInvocation", "ssm:DescribeInstanceInformation"], "Resource": "*"}
  ]
}
EOF
aws iam create-policy --policy-name inspectra-deploy-boundary \
  --description "Most the Inspectra GitHub deploy role can ever do" \
  --policy-document file://boundary.json
```

The setup user's steps follow.

#### 1. Names used below

```bash
set -euo pipefail
REGION=ap-south-1
INSTANCE_ID=i-0123456789abcdef0   # your EC2 instance ID
ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
BUCKET=inspectra-deploy-$ACCOUNT_ID
REPO_SUB=SiddharthSingh00769@144914078/Inspectra@1483756825   # owner@owner-id/repo@repo-id
ROLE_NAME=inspectra-github-deploy
```

#### 2. GitHub sign-in, release bucket and deploy role

```bash
# GitHub's OIDC identity provider (once per AWS account; skip if it exists).
aws iam create-open-id-connect-provider \
  --url https://token.actions.githubusercontent.com \
  --client-id-list sts.amazonaws.com
# If the CLI asks for a thumbprint, add:
#   --thumbprint-list 6938fd4d98bab03faadb97b34396831e3780aea1

# Private bucket for release packages, deleted after 7 days.
aws s3api create-bucket --bucket "$BUCKET" --region "$REGION" \
  --create-bucket-configuration LocationConstraint="$REGION"
aws s3api put-public-access-block --bucket "$BUCKET" \
  --public-access-block-configuration \
  BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
aws s3api put-bucket-lifecycle-configuration --bucket "$BUCKET" \
  --lifecycle-configuration '{"Rules":[{"ID":"expire-releases","Status":"Enabled",
    "Filter":{"Prefix":"releases/"},"Expiration":{"Days":7}}]}'

# Role that only workflows on this repository's main branch can use.
cat > trust.json <<EOF
{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Principal": {"Federated": "arn:aws:iam::$ACCOUNT_ID:oidc-provider/token.actions.githubusercontent.com"},
    "Action": "sts:AssumeRoleWithWebIdentity",
    "Condition": {"StringEquals": {
      "token.actions.githubusercontent.com:aud": "sts.amazonaws.com",
      "token.actions.githubusercontent.com:sub": "repo:$REPO_SUB:ref:refs/heads/main"
    }}
  }]
}
EOF

# What the role may do: write and read release packages, run a command on
# this one instance with the standard shell document, and read the result.
cat > permissions.json <<EOF
{
  "Version": "2012-10-17",
  "Statement": [
    {"Sid": "ReleasePackages", "Effect": "Allow",
     "Action": ["s3:PutObject", "s3:GetObject"],
     "Resource": "arn:aws:s3:::$BUCKET/releases/*"},
    {"Sid": "RunDeployOnInstance", "Effect": "Allow",
     "Action": "ssm:SendCommand",
     "Resource": ["arn:aws:ec2:$REGION:$ACCOUNT_ID:instance/$INSTANCE_ID",
                  "arn:aws:ssm:$REGION::document/AWS-RunShellScript"]},
    {"Sid": "ReadDeployStatus", "Effect": "Allow",
     "Action": ["ssm:GetCommandInvocation", "ssm:DescribeInstanceInformation"],
     "Resource": "*"}
  ]
}
EOF
# The boundary must already exist (created by an administrator, see
# "Administrator: the permissions boundary" below). Check it matches.
BOUNDARY_ARN=arn:aws:iam::$ACCOUNT_ID:policy/inspectra-deploy-boundary
aws iam get-policy-version --policy-arn "$BOUNDARY_ARN" --query PolicyVersion.Document \
  --version-id "$(aws iam get-policy --policy-arn "$BOUNDARY_ARN" --query Policy.DefaultVersionId --output text)"
aws iam create-role --role-name "$ROLE_NAME" --assume-role-policy-document file://trust.json \
  --permissions-boundary "$BOUNDARY_ARN"
aws iam put-role-policy --role-name "$ROLE_NAME" --policy-name inspectra-deploy \
  --policy-document file://permissions.json

echo "AWS_DEPLOY_ROLE_ARN = arn:aws:iam::$ACCOUNT_ID:role/$ROLE_NAME"
echo "DEPLOY_S3_BUCKET    = $BUCKET"
echo "EC2_INSTANCE_ID     = $INSTANCE_ID"
```

The repository name in the role's condition is case-sensitive; keep
`SiddharthSingh00769/Inspectra` as GitHub shows it.

#### 3. Let Systems Manager reach the instance

This adds one AWS-managed policy to the instance's existing IAM role and
changes nothing else in it.

```bash
PROFILE_ARN=$(aws ec2 describe-instances --instance-ids "$INSTANCE_ID" \
  --query 'Reservations[0].Instances[0].IamInstanceProfile.Arn' --output text)
INSTANCE_ROLE=$(aws iam get-instance-profile --instance-profile-name "${PROFILE_ARN##*/}" \
  --query 'InstanceProfile.Roles[0].RoleName' --output text)
aws iam attach-role-policy --role-name "$INSTANCE_ROLE" \
  --policy-arn arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore
```

**Prototype warning** — [PCB deletion](PCB-DELETION.md) is available without authentication after deployment. Anyone with API access can delete registrations.
