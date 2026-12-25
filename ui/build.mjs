import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import * as esbuild from 'esbuild';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const srcDir = path.join(__dirname, 'src');
const distDir = path.join(__dirname, 'dist');
const templatePath = path.join(srcDir, 'template.html');
const entryPath = path.join(srcDir, 'app.js');
const outPath = path.join(distDir, 'app.html');

const result = await esbuild.build({
  entryPoints: [entryPath],
  bundle: true,
  format: 'iife',
  target: ['es2020'],
  minify: true,
  write: false,
  legalComments: 'none',
});

const jsCode = result.outputFiles[0].text.replace(/<\/script/gi, '<\\/script');
const template = fs.readFileSync(templatePath, 'utf8');
const marker = '/*__INLINE_APP_JS__*/';
if (!template.includes(marker)) {
  throw new Error(`Missing marker ${marker} in ${templatePath}`);
}

const finalHtml = template.replace(marker, () => jsCode);
fs.mkdirSync(distDir, { recursive: true });
fs.writeFileSync(outPath, finalHtml, 'utf8');
console.log(`Built ${outPath} (${Buffer.byteLength(finalHtml, 'utf8')} bytes)`);
