// 构建产物不得引用任何公网资源（主设计；SPA 增补 D9；设计文档 §7.2）。
//
// 字体、图标都应该是 bundle 里的文件。这里只查最容易漏进来的两处：
// index.html 里的外链 <link> / <script src>，和 CSS 里的 url(http…) / @import http…。
// JS 分块不查——mermaid 这类库的源码里有大量文档链接字符串，那不是资源引用。
import { readdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'

const dist = fileURLToPath(new URL('../../src/canon/web/static/dist/', import.meta.url))
const problems = []

const html = readFileSync(join(dist, 'index.html'), 'utf8')
for (const m of html.matchAll(/<(?:link|script)\b[^>]*\b(?:href|src)\s*=\s*["']?(?:https?:)?\/\/[^"'\s>]*/gi)) {
  problems.push(`index.html: ${m[0]}`)
}

function walk(dir) {
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const path = join(dir, entry.name)
    if (entry.isDirectory()) walk(path)
    else if (path.endsWith('.css')) {
      const css = readFileSync(path, 'utf8')
      for (const m of css.matchAll(/url\(\s*["']?(?:https?:)?\/\/[^)]*\)|@import\s+["']?(?:https?:)?\/\/[^;]*/gi)) {
        problems.push(`${path}: ${m[0]}`)
      }
    }
  }
}
walk(dist)

if (problems.length) {
  console.error(`构建产物引用了公网资源：\n${problems.join('\n')}`)
  process.exit(1)
}
console.log('dist 未引用公网资源 ✓')
