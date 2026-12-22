This is a [Next.js](https://nextjs.org) project bootstrapped with [`create-next-app`](https://nextjs.org/docs/app/api-reference/cli/create-next-app).

## Getting Started

First, run the development server:

```bash
npm run dev
# or
yarn dev
# or
pnpm dev
# or
bun dev
```

Open [http://localhost:3000](http://localhost:3000) with your browser to see the result.

## Virtual machine simulation

Start the existing FastAPI backend, then run `npm install` and `npm run dev` in
`dashboard`. On **Inspect Photos**, add the original PCB photos and select a
registered design if desired. Do not start the normal inspection queue. In the
same browser tab, open **Live Monitoring** and press **Start** in the 3D Machine
Simulation card. The existing queue submits one original photo at the virtual
camera; sorting waits for that inspection's actual decision and S3 upload.

Pause finishes the current virtual cycle and waits before the next photo. Stop
does not cancel an inspection already sent to the backend. Both PASS and FAIL are sorted. Errors or
missing results require operator attention. The queue and simulation are
kept in the current browser tab, not shared across devices or preserved after a
full reload. The separate CSV simulator remains an independent client. No real
motor, sensor or servo is controlled by the 3D simulation.

You can start editing the page by modifying `app/page.tsx`. The page auto-updates as you edit the file.

This project uses [`next/font`](https://nextjs.org/docs/app/building-your-application/optimizing/fonts) to automatically optimize and load [Geist](https://vercel.com/font), a new font family for Vercel.

## Learn More

To learn more about Next.js, take a look at the following resources:

- [Next.js Documentation](https://nextjs.org/docs) - learn about Next.js features and API.
- [Learn Next.js](https://nextjs.org/learn) - an interactive Next.js tutorial.

You can check out [the Next.js GitHub repository](https://github.com/vercel/next.js) - your feedback and contributions are welcome!

## Deploy on Vercel

The easiest way to deploy your Next.js app is to use the [Vercel Platform](https://vercel.com/new?utm_medium=default-template&filter=next.js&utm_source=create-next-app&utm_campaign=create-next-app-readme) from the creators of Next.js.

Check out our [Next.js deployment documentation](https://nextjs.org/docs/app/building-your-application/deploying) for more details.
