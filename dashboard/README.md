# Inspectra dashboard

Run the following commands from `dashboard/` with the repository's
`contracts/` directory alongside it.

```sh
npm ci
npm run dev
```

Open http://localhost:3000. By default the dashboard calls the FastAPI service
at http://127.0.0.1:8000. See [.env.example](.env.example) for overrides.
Public environment variables are read at build time.

For sample data, set `NEXT_PUBLIC_USE_MOCKS=true` in `.env.local`.
Edit fixtures in [contracts/mocks](../contracts/mocks). Both development
and production npm scripts regenerate `public/mock/` from that directory.
The generated copies are ignored by Git.

## Checks and deployment

```sh
npm run lint
node --test tests/*.test.cjs
npm run build
```

See [EC2 deployment](../docs/DEPLOY.md) for the release workflow.

## Virtual machine simulation

With the backend running, open `/inspect` as a Production Manager. The
Inspect Photos navigation link is hidden. Queue original photos and optionally
select a registered design. Leave the normal inspection queue stopped.
In the same tab, open Live Monitoring and press Start in the 3D Machine
Simulation card. The virtual camera submits one photo at a time. Sorting
waits for the actual inspection decision and initial upload outcome.

Pause finishes the current virtual cycle. Stop leaves any submitted inspection
running on the server. The queue lives in the current browser tab and is lost
on a full reload. The 3D animation does not control physical actuators.
