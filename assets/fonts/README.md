# 字体目录

仓库不内置字体文件（部分中文字体的授权不允许随代码重新分发）。

渲染 PDF 时，程序会按以下顺序查找中文字体：

1. 环境变量 `APP_FONT` 指定的字体文件
2. 系统常见中文字体（Linux 的 Noto CJK、macOS 的 Songti / Hiragino、Windows 的 simsun 等）

若找不到字体，请安装开源中文字体并设置：

```bash
export APP_FONT=/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc
```

页面标题的装饰字体（可选）：把你有授权的字体放到本目录并命名为
`fzxbs.ttf` / `fzxbs.woff2` / `fzxbs.otf`，服务启动时会自动加载；没有时会回退到系统字体。
