# CineFR

在 Windows 上给电影配双语字幕。看 B 站视频时，Edge 扩展能提前听译播放器已缓冲的独立音轨，拖动进度条时按视频时间切换字幕。用本地播放器时，桌面版可以直接听译扬声器或耳机里的法语对白。

**[两页项目说明 PDF](docs/CineFR.pdf)** · [低配显卡与一键部署指南](低配显卡与一键部署.md) · [网页字幕指南](网页字幕使用说明.md) · [桌面版指南](使用说明.md) · [MIT 许可证](LICENSE)

| 使用方式 | 音频与时间轴 | 语言 |
| --- | --- | --- |
| 网页预译 | B 站播放器的 MP4/AAC 分段音频，按视频时间定位 | 法、英、西、葡、意、俄、日、韩 → 简体中文 |
| 桌面听译 | WASAPI 回环采集整个输出设备，从开始监听时计时 | 法语 → 简体中文 |

两种方式均可导出双语 SRT。请在刷新、停止并清空、换集或切换源语言前先导出需要保留的字幕。

## 安装

目标环境为 Windows 10/11 x64。网页扩展以 Edge 为测试环境。需要联网下载模型，请预留约 15–22GB 磁盘空间。

### 网页字幕一键部署（推荐，无需 AI 助手，支持 12G / 8G / 6G 显卡与无独显机器）

克隆或解压本仓库后，在 PowerShell 里运行（或双击 `CineFR-Setup-Web.cmd`）：

```powershell
git clone https://github.com/Zengyi-Xu/CineFR.git
cd CineFR
powershell -NoProfile -ExecutionPolicy Bypass -File .\setup_web.ps1
```

脚本会自动检测显卡显存并选择档位（也可用 `-GpuTier 8g` 等手动指定），自动安装缺失的 Python 3.12/3.13 与 Ollama、创建精简 `.venv`（不装桌面 GUI 与 Qwen4 模型）、修复 OEM 电脑管家旧 MSVC DLL 注入导致的崩溃、拉取对应档位模型并运行真实自检 `smoke_web.py`。最后会给出浏览器扩展「加载解压缩的扩展」的手动步骤（manifest 已固定 `key`，扩展 ID 固定为 `aegakdagpdbgpgdkkadafakbmpmjbmad`）。

| 档位 | 显存 | 语音识别 | 初译 | 润色 |
| --- | --- | --- | --- | --- |
| `12g` | ≥10 GiB（12G 卡实测） | Whisper large-v3 FP16 | MiLMMT-12B Q4_K_M（全 GPU） | Gemma 4 E4B（核显优先，无核显用 CPU） |
| `8g` | 7–10 GiB | Whisper large-v3-turbo FP16 | TranslateGemma-4B（全 GPU，合计约 5GB 显存） | 同上 |
| `6g` | 4.8–7 GiB | Whisper large-v3-turbo INT8 | TranslateGemma-4B（全 GPU，实测合计约 4.7GB 显存） | 同上 |
| `cpu` | 无独显 / <4.8 GiB | OpenVINO Whisper（核显或 CPU） | TranslateGemma-4B（CPU） | 同上（Vulkan 核显或 CPU） |

完整手动部署、参数覆盖、扩展安装截图级文字步骤与排错方法见 **[低配显卡与一键部署指南](低配显卡与一键部署.md)**。


<details>
<summary>纯手动安装（不用一键脚本，按电脑档位手动安装对应模型，点击展开）</summary>

如果是朋友直接发你的 zip 压缩包，解压后进入 `CineFR` 文件夹即可（无需 `git clone`；压缩包根目录也附带了 `先看我_安装说明.txt`）。先确保已装 Python 3.12/3.13（64 位）和 [Ollama](https://ollama.com/download/windows) 并启动托盘 Ollama，然后在项目目录执行通用前置：

```powershell
py -3.13 -m venv .venv
# 若无 py 启动器则改用：python -m venv .venv（需 Python 3.12 或 3.13 64位）
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements-web.txt
```

再按显存选对应档位执行（末尾 `hw_profile.py --write-config` 会保存档位配置，确保运行时加载对应模型）：

**12g 档（12GB 及以上显卡）**

```powershell
.\.venv\Scripts\python.exe -m pip install --only-binary=:all: -r requirements-cuda.txt
ollama pull hf.co/mradermacher/MiLMMT-46-12B-v1.0-GGUF:Q4_K_M
ollama pull gemma4:e4b
.\.venv\Scripts\python.exe -X utf8 -c "from download import install_vad, install, CUDA_REPOS; install_vad(); install('cuda_large', *CUDA_REPOS['cuda_large'])"
.\.venv\Scripts\python.exe hw_profile.py --write-config --gpu-profile 12g
```

**8g 档（8GB 显卡）**

```powershell
.\.venv\Scripts\python.exe -m pip install --only-binary=:all: -r requirements-cuda.txt
ollama pull translategemma:4b
ollama pull gemma4:e4b
.\.venv\Scripts\python.exe -X utf8 -c "from download import install_vad, install, CUDA_REPOS; install_vad(); install('cuda_turbo', *CUDA_REPOS['cuda_turbo'])"
.\.venv\Scripts\python.exe hw_profile.py --write-config --gpu-profile 8g
```

**6g 档（6GB 显卡）**

```powershell
.\.venv\Scripts\python.exe -m pip install --only-binary=:all: -r requirements-cuda.txt
ollama pull translategemma:4b
ollama pull gemma4:e4b
.\.venv\Scripts\python.exe -X utf8 -c "from download import install_vad, install, CUDA_REPOS; install_vad(); install('cuda_turbo', *CUDA_REPOS['cuda_turbo'])"
.\.venv\Scripts\python.exe hw_profile.py --write-config --gpu-profile 6g
```

**cpu 档（无 N 卡或显存小于 5GB）**

```powershell
ollama pull translategemma:4b
ollama pull gemma4:e4b
.\.venv\Scripts\python.exe -X utf8 -c "from download import install_vad, install, REPOS; install_vad(); install('turbo', *REPOS['turbo'])"
.\.venv\Scripts\python.exe hw_profile.py --write-config --gpu-profile cpu
```

纯手动装完后执行一次 `.\.venv\Scripts\python.exe runtime_fix.py`（修复旧版 MSVC DLL；若提示被占用先退出托盘 Ollama），再运行 `.\.venv\Scripts\python.exe smoke_web.py` 自检，然后按下方「第一次看视频」手动加载扩展即可。
</details>

### 桌面版安装（本地播放器浮窗字幕）

1. 在项目目录运行 `setup.cmd`（安装 Python 3.12/3.13 依赖与 OpenVINO 模型）；使用 NVIDIA 显卡时再运行 `setup_cuda.cmd`。
2. 安装 [Ollama](https://ollama.com/download/windows)，拉取模型：

```powershell
ollama pull hf.co/mradermacher/MiLMMT-46-12B-v1.0-GGUF:Q4_K_M
ollama pull gemma4:e4b
```

### 第一次看视频

- **网页**　运行 `CineFR-Web.cmd`，保持窗口打开。在 `edge://extensions/` 开启开发人员模式，选择“加载解压缩的扩展”，选中仓库的 [extension](extension/) 目录。刷新 B 站视频页，等播放器开始缓冲，再点 CineFR，选择源语言和“暂停视频并提前听译”。等面板显示已有几秒余量，再手动播放。也可以直接选“边看边译”。
- **桌面**　运行 `CineFR.cmd`，选择播放器正在使用的输出设备，先点“测试样本”，再点“开始听译”。使用网页预译时建议停止桌面听译，避免出现两层字幕。

**联网范围**　音频识别、初译和润色在本机运行。网页自动资料卡默认开启。扩展会将视频页标题、路径和简介送到本机服务。本地资料卡和缓存都未命中时，程序可能把作品名、人名或主题关键词发给 DuckDuckGo 或 Bing，并访问搜索到的网页。若不希望自动检索，在开始前取消勾选“未手动选卡时自动匹配/生成资料卡”。手动选卡仍可使用。

## 一句字幕经过哪些模块

| 模块 | 作用 |
| --- | --- |
| [extension/](extension/) 与 [web_bridge.py](web_bridge.py) | 缓存分段音轨、解析时间戳，优先处理当前播放位置附近的片段。网页只显示当前一句。 |
| [main.py](main.py)、[sound.py](sound.py)、[session.py](session.py) | 控制桌面浮窗、系统音频分句、预览、定稿和 SRT 导出。 |
| [engine.py](engine.py)、[cuda_asr.py](cuda_asr.py)、[languages.py](languages.py) | 选择识别设备、运行 Whisper，处理不同语言的分句和过滤规则。 |
| [ollama_mt.py](ollama_mt.py) | MiLMMT 逐句初译，Gemma 4 E4B 参考上下文和本句命中的专名润色。润色失败时保留初译。 |
| [story_cards.py](story_cards.py)、[stories/](stories/)、[auto_cards.py](auto_cards.py) | 手动选卡、按标题匹配、读取缓存，必要时在空闲时检索并生成资料卡。 |

## 部署说明

- 桥接服务监听 `127.0.0.1:17862`，可查看[本机状态](http://127.0.0.1:17862/health)。扩展清单中的公钥用于稳定扩展 ID，需与桥接允许的来源对应。
- Ollama 初译和润色实例分别使用本机端口 `11434` 和 `11435`。润色实例禁用 CUDA，并通过 Vulkan 物理设备枚举自动挑选非 NVIDIA 的集成显卡，不会误占小显存独显；找不到核显时回退 CPU。可用 `CINEFR_OLLAMA_MODEL`、`CINEFR_OLLAMA_POLISH_MODEL`、`CINEFR_GPU_PROFILE` 和 `CINEFR_POLISH_CTX` 覆盖默认配置，本机持久配置写在 `cinefr_profile.json`。
- 环境自检与排错：`.venv\Scripts\python.exe smoke_web.py`（可加 `--quick` 或 `--fix`）。自检在独立子进程里加载各模型，即使某个原生库崩溃也能报告具体失败环节。`runtime_fix.py` 会在每次启动 Ollama 前自动检查并替换被 OEM 软件污染的旧版 MSVC 运行库 DLL。
- 网页模式只支持主页面播放器通过 MediaSource 追加的独立、未加密 MP4/AAC 音轨。提前量由缓冲和推理速度共同决定。桌面模式会听到系统提示音，暂停或拖动播放器会影响 SRT 对齐。
- 桌面可选的识别复核与中文润色分开运行。Strata 和 Qwen4 需另行准备，未配置时自动模式可回退到 Qwen3。旧版 Hy-MT3 和说话人分离代码保留供参考，当前网页听译未启用这两项。

## 测试与许可

完成安装后，在项目根目录执行以下命令。测试音频由 Windows 法语语音合成，可用 [sample.ps1](sample.ps1) 重新生成。真实设备采集测试默认跳过。

```powershell
.\.venv\Scripts\python.exe -m unittest test_app test_bridge
```

可选的浏览器测试需要 Edge、Node.js、`playwright-core` 和正在运行的网页服务。执行 `node test_extension.cjs` 使用本地样音，增加 `--bili` 可改为访问公开测试页。

项目源码采用 [MIT](LICENSE) 许可证。模型权重、第三方运行库和个人字幕记录不随仓库发布。第三方依赖及模型适用各自的许可条款。示例资料卡中的译名可按需要编辑。
