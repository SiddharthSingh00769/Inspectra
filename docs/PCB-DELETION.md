# Permanent PCB deletion

On Registered PCBs, choose Delete PCB in Cards or List, enter the exact name,
then select Delete permanently. Past inspections and analytics remain.
The golden image will no longer be available for comparisons.

The prototype needs no deletion key or special environment variables.
The deployed dashboard uses the same origin as the API over HTTP or HTTPS.
The proxy must preserve the browser Host, scheme and Origin and allow DELETE
on /boards/{id}. Local development also supports the dashboard on port 3000
with a direct loopback backend.

**Anyone who can reach the API can reproduce the request and permanently
delete a registered PCB.** The browser origin check and typed confirmation
do not authenticate users. Limit network access to trusted prototype users.
Keep other machines sharing the same tables idle. Operation guards are local
to one backend process.

The backend checks the registration version and unfinished inspections.
A cleanup warning means the registration was removed but some files remain.
Check the backend logs for failed paths. S3 version history and backups
are outside the scope of this operation.
