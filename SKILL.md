---
name: md-scroll-video
description: 将一篇 Markdown/纯文字文章配一张头图，渲染成竖屏长文滚动视频 MP4。当用户说「帮我生成滚动视频」「把这篇文章做成滚动视频」「文字滚动视频」并粘贴文章或上传 .md/.txt 文件时触发；适用于本地电脑与云端电脑，输出成品视频，不做改写、查重或数据登记。
agent_created: true
---

# 文章滚动视频生成

## 用途

把用户提供的文章（粘贴文本或上传 .md/.txt）渲染成 1080×1920、30fps、结尾停留 5 秒、无声的竖屏长文滚动视频 MP4。固定参数，不询问参数，不输出预览图或自检报告，只交付视频文件。

## 执行流程

### 1. 接收文章

- 上传 `.md` / `.txt` 文件：直接使用该文件路径，不改写内容。
- 直接粘贴文本：原文保存为当前工作目录下的临时 UTF-8 `.md` 文件，保留原样，不改写、不润色、不删节。
- 文章自带的 YAML frontmatter、`## 发布配套`、`## 改写自检` 由渲染脚本自动忽略，无需手工处理。

### 2. 接收头图

- 用户已上传图片：记作头图路径，稍后传给 `--header`。
- 用户未上传头图：**只问一句**「没有头图，要不要我帮你 AI 生成一张？」，不再追问其他细节。
  - 用户同意且当前环境具备 AI 生图能力：按文章主题生成一张竖版（约 9:16）贴题头图，画面不放文字，保存为图片后传给 `--header`。
  - 用户拒绝，或当前环境没有 AI 生图能力：直接传 `--no-header`（脚本会自动上移正文起点，不留顶部空白）。

### 3. 环境自检（仅首次或脚本报错时）

依次确认三项，缺哪项补哪项，不要每次都重复安装：

```bash
python3 -c "import PIL, numpy"
ffmpeg -version | head -1
fc-list :lang=zh | head -1    # Linux 中文字体检查；macOS 可跳过
```

- 缺 Python 依赖：`python3 -m pip install pillow numpy`
- 缺 ffmpeg：Linux `apt-get update && apt-get install -y ffmpeg`；macOS `brew install ffmpeg`
- 缺中文字体：Linux `apt-get install -y fonts-noto-cjk`；macOS 系统自带，无需安装

### 4. 渲染视频

用 Skill 自带脚本 `scripts/render_scroll_video.py`（同目录 `py_env.py` 为解释器自愈引导，勿拆分）。固定命令，**不要加 `--preview`**：

```bash
python3 "<skill目录>/scripts/render_scroll_video.py" "<文章.md>" \
  --res 1080x1920 --fps 30 --hold-end 5 --encoder auto \
  --header "<头图路径>" \
  -o "<当前工作目录>/<文章标题>_滚动视频.mp4"
```

无头图时把 `--header "<头图路径>"` 换成 `--no-header`。视频默认无声、开头停留 0.5 秒、自动择机使用硬件编码或 libx264，云端无需额外参数。`<文章标题>` 取文章首个 Markdown 标题或首行，去掉文件名非法字符，不超过 30 字。

### 5. 交付

只把生成的 `.mp4` 文件呈现给用户，附一句简短说明（含文件名）。不生成三联帧预览图，不输出排版自检、查重或台账信息，不主动修改文章内容。
