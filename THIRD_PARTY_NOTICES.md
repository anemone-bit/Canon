# 第三方声明

Canon 以 [MIT](LICENSE) 许可证发布。下面列出仓库里取自其它项目的部分，它们保留各自的版权和许可证。

依赖包不在仓库里，安装时从 `uv.lock`、`frontend/package-lock.json` 指定的来源下载，适用各包自己的许可证。

## WeKnora

- 项目：<https://github.com/Tencent/WeKnora>
- 许可证：MIT
- 用在：`src/canon/agent/context_budget.py`，判断「上下文超长」的报错匹配清单与判定顺序，改编自 `internal/agent/compaction/overflow.go`，有删减和改动

```text
Copyright (C) 2026 Tencent.  All rights reserved.

Permission is hereby granted, free of charge, to any person obtaining
a copy of this software and associated documentation files (the
"Software"), to deal in the Software without restriction, including
without limitation the rights to use, copy, modify, merge, publish,
distribute, sublicense, and/or sell copies of the Software, and to
permit persons to whom the Software is furnished to do so, subject to
the following conditions:

The above copyright notice and this permission notice shall be
included in all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND,
EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF
MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT.
IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY
CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT,
TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE
SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
```
