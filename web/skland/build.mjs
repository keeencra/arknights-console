import { build } from 'esbuild'
import fs from 'node:fs'
import path from 'node:path'
const dir = '../server/bridge'
const result = await build({ entryPoints: ['skland/worker.mjs'], bundle: true, platform: 'browser',
  format: 'esm', target: 'es2022', outfile: dir + '/skland.mjs', metafile: true, legalComments: 'inline' })
const packages = new Set(['qrcode.react'])
for (const input in result.metafile.inputs) {
  const name = input.match(/node_modules\/((?:@[^/]+\/)?[^/]+)/)?.[1]
  if (name) packages.add(name)
}
let notices = ''
for (const name of [...packages].sort()) {
  const pkg = path.join('node_modules', name)
  const meta = JSON.parse(fs.readFileSync(path.join(pkg, 'package.json'), 'utf8'))
  const license = fs.readdirSync(pkg).find(s => /^licen[cs]e(\..*)?$/i.test(s))
  let text = license ? fs.readFileSync(path.join(pkg, license), 'utf8') : ''
  if (!text && name === 'skland-kit' && meta.license === 'MIT') {
    const mit = fs.readFileSync('node_modules/defu/LICENSE', 'utf8')
    text = 'Copyright (c) enpitsulin\n\n' + mit.slice(mit.indexOf('Permission is hereby granted'))
  }
  notices += [name + ' ' + meta.version + ' · ' + meta.license,
    typeof meta.author === 'string' ? meta.author : meta.author?.name, meta.homepage, text, '\n'].join('\n')
  if (!text) console.warn('No license file in npm package:', name, meta.license)
}
fs.writeFileSync(dir + '/THIRD_PARTY.txt', notices)
