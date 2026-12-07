// Copies the contract mocks (contracts/mocks, the source of truth) into
// public/mock, which the dashboard serves when NEXT_PUBLIC_USE_MOCKS=true.
// Runs before `npm run dev` and `npm run build`.
import { cpSync, rmSync } from "node:fs";
import { fileURLToPath } from "node:url";

const source = fileURLToPath(new URL("../../contracts/mocks", import.meta.url));
const target = fileURLToPath(new URL("../public/mock", import.meta.url));

rmSync(target, { recursive: true, force: true });
cpSync(source, target, { recursive: true });
console.log("Mocks synced from contracts/mocks");
