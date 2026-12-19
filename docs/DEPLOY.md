# Deploying Inspectra to EC2 from GitHub

Every push to `main` that touches the app runs `.github/workflows/deploy.yml`:

1. **Tests:** backend `pytest`, dashboard lint and `node --test`.
2. **Package:** `git archive` of the backend and of the dashboard (same files
   as the manual deploy), plus `deploy/ec2-deploy.sh`.
3. **Sign in to AWS with OIDC:** GitHub gets short-lived credentials for one
   IAM role. No AWS keys and no SSH key are stored in GitHub.
4. **Upload** the packages to an S3 bucket, then ask **AWS Systems Manager**
   (Run Command) to run `deploy/ec2-deploy.sh` on the instance as root. SSH
   stays limited to your own IP.
5. **On the instance** the script deploys only what changed (backend,
   frontend or both), waits while an inspection is running, builds the new
   release next to the live one, switches to it, runs the health checks
   and rolls back by itself if they fail. Details are at the top of
   `deploy/ec2-deploy.sh`.

You can also run it by hand: **Actions → Deploy to EC2 → Run workflow**
(choose `auto`, `backend`, `frontend` or `both`).

Everything here fits the AWS free tier: Run Command and OIDC cost nothing,
the release packages are about 35 MB each and the bucket deletes them after
7 days. GitHub Actions minutes are free for public repositories.

## One-time setup

Run steps 1 to 3 in **AWS CloudShell** (the `>_` icon in the AWS console,
region **Asia Pacific (Mumbai) ap-south-1**). Replace the instance ID first.

### 1. Names used below

```bash
REGION=ap-south-1
INSTANCE_ID=i-0123456789abcdef0   # your EC2 instance ID
ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
BUCKET=inspectra-deploy-$ACCOUNT_ID
REPO=SiddharthSingh00769/Inspectra
ROLE_NAME=inspectra-github-deploy
```

### 2. GitHub sign-in, release bucket and deploy role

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
      "token.actions.githubusercontent.com:sub": "repo:$REPO:ref:refs/heads/main"
    }}
  }]
}
EOF
aws iam create-role --role-name "$ROLE_NAME" --assume-role-policy-document file://trust.json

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
aws iam put-role-policy --role-name "$ROLE_NAME" --policy-name inspectra-deploy \
  --policy-document file://permissions.json

echo "AWS_DEPLOY_ROLE_ARN = arn:aws:iam::$ACCOUNT_ID:role/$ROLE_NAME"
echo "DEPLOY_S3_BUCKET    = $BUCKET"
echo "EC2_INSTANCE_ID     = $INSTANCE_ID"
```

The repository name in the role's condition is case-sensitive; keep
`SiddharthSingh00769/Inspectra` as GitHub shows it.

### 3. Let Systems Manager reach the instance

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

### 4. Check the instance (over SSH, as today)

```bash
# The SSM agent ships with Ubuntu AMIs as a snap. Restart it so it picks up
# the new policy now (install it with the second line if it is missing).
sudo snap restart amazon-ssm-agent
# sudo snap install amazon-ssm-agent --classic

# The deploy script expects these; each line should print a path or version.
ls /opt/nodejs/bin/node          # Node used for npm ci and the build
python3.11 -m venv --help >/dev/null && echo "python3.11 venv ok"   # only used when requirements.txt changes
df -h /home/ubuntu/inspectra     # needs about 2 GB free for a frontend build
```

If `python3.11 -m venv` fails, run `sudo apt install python3.11-venv`.

Back in CloudShell, the instance should show `Online` within a few minutes:

```bash
aws ssm describe-instance-information \
  --query 'InstanceInformationList[].[InstanceId,PingStatus]' --output table
```

The instance needs outbound HTTPS (the default security group allows it).
No inbound rule changes are needed.

### 5. GitHub repository variables

In GitHub: **Settings → Secrets and variables → Actions → Variables →
New repository variable**. These are not secrets; no secrets are needed.

| Variable | Value |
|---|---|
| `AWS_DEPLOY_ROLE_ARN` | printed at the end of step 2 |
| `DEPLOY_S3_BUCKET` | printed at the end of step 2 |
| `EC2_INSTANCE_ID` | your instance ID |
| `AWS_REGION` | optional, defaults to `ap-south-1` |

### 6. First deploy

Run **Actions → Deploy to EC2 → Run workflow** with `both`. The first run:

- adds `zz-github-deploy.conf` to
  `/etc/systemd/system/inspectra-backend.service.d/` and
  `/etc/systemd/system/inspectra-frontend.service.d/`. It is written from
  the services' current settings with only the paths swapped for
  `/home/ubuntu/inspectra/current-backend`, `current-frontend` and
  `current-venv`. Your own override files, environment variables, Nginx,
  IAM role, DynamoDB, S3, IoT and `/home/ubuntu/inspectra/storage` are not
  touched.
- creates `/home/ubuntu/inspectra/updates/main-<commit>/app`, copies over
  server-only files from the live release (`config/camera_calibration.yaml`,
  `.env`, `inspection/references/`), reuses the live virtualenv when it
  already satisfies `requirements.txt`, builds the dashboard and switches.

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
HEALTH_TIMEOUT_SECONDS=180
```

The full list is at the top of `deploy/ec2-deploy.sh`.

## While an inspection is running

Before restarting the backend the script waits up to 10 minutes while
`/photo-progress/live/current` shows a photo being processed or a recent
inspection has status `inspecting`, then gives up without changing
anything. Run the workflow again later, or tick **skip busy check**.
Identifications (overview sweeps) are not checked, because the backend has
no endpoint that lists them.

## Rolling back by hand

Each successful deploy keeps the previous release and records it in
`/home/ubuntu/inspectra/deploy-state/`:

```bash
cd /home/ubuntu/inspectra
sudo ln -sfn "$(cat deploy-state/previous-backend)" current-backend
sudo ln -sfn "$(cat deploy-state/previous-venv)" current-venv
sudo ln -sfn "$(cat deploy-state/previous-frontend)" current-frontend
sudo systemctl restart inspectra-backend inspectra-frontend
```

Then delete `deploy-state/backend.hash` and `deploy-state/frontend.hash`
so the next run deploys both again. `deploy-state/history.log` lists every
deploy.

## Turning it off

- Stop deploys: delete the three repository variables (runs then fail at
  the first step), or disable the workflow under **Actions**.
- Go back to your own systemd paths: delete the two `zz-github-deploy.conf`
  files and run `sudo systemctl daemon-reload`, then restart the services.
  Each file lists the old `WorkingDirectory` and `ExecStart` it replaced.
- In AWS: delete the `inspectra-github-deploy` role, the bucket, and
  detach `AmazonSSMManagedInstanceCore` from the instance role.

Anyone who can push to `main` can run code on the instance through this
workflow, the same as with the manual deploy. Keep `main` protected.
