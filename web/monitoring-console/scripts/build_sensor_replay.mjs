// Uses the already installed Vite toolchain; generated CLI stays outside Git.
import { build } from 'vite';
import { isAbsolute, relative, resolve } from 'node:path';
import { tmpdir } from 'node:os';
import { fileURLToPath } from 'node:url';
const temporaryRoot = resolve(tmpdir());
const outDir = resolve(process.argv[2] ?? resolve(temporaryRoot, 'aegis76a-cli'));
const relativeToTemporary = relative(temporaryRoot, outDir);
if (!relativeToTemporary || relativeToTemporary.startsWith('..') || isAbsolute(relativeToTemporary)) throw Error('Build output must be under the temporary directory');
await build({configFile: false, root: fileURLToPath(new URL('..', import.meta.url)),
  build: {ssr: fileURLToPath(new URL('../src/sensor/replay-cli.ts', import.meta.url)), outDir, emptyOutDir: false,
    rollupOptions: {output: {entryFileNames: 'sensor-replay.mjs'}}}});
