# 给本机 Codex 的接手指南

目标是让使用者口述或填表，然后阅读报告。这个项目只代看明确指定的场次。用户让你配置时直接执行下列步骤。仅收到一个链接而意图不清时先说明用途，不擅自安装或录制。遵守当前设备和组织的权限要求。

## 安装与验证

1. 确认在她的 macOS 本机执行，检查 Chrome、已有工作目录和可用空间。若在云端或只能聊天，明确需要在桌面端切到本机。下载公开仓库不需要 GitHub 账号。优先使用已解压的项目。只有地址时，用系统 curl 下载 https://codeload.github.com/Dylan-Nihilo/live-review-mac/zip/refs/heads/main 到临时目录，再用系统 ditto -x -k 解压，核查内容，放入用户目录下固定的 live-review-mac 文件夹。不要覆盖已有资料或在临时目录里长期运行。已有安装先复用，升级先看版本差异。
2. 核对 setup.command、requirements-live.txt、live_setup.py 和 live_analysis.py 的实际行为。从项目根目录执行 `/bin/zsh setup.command`。无需 sudo。脚本优先用已有 uv，缺少时从 Astral 官方安装到项目 data/bin。使用项目 .venv 准备 Python 3.12 和依赖，优先用已有 FFmpeg，缺失时使用项目内的原生二进制。首次运行会在用户缓存准备识别模型。缺 Chrome 时使用官方来源，按系统要求完成安装，不能关闭系统防护。
3. 核实真机自检结果。它会验证 Chrome 能播放本地视频、FFmpeg、OCR、语音模型加载、Excel 初始化和实际模型对虚构证据的分析。区分发现命令、已登录、实际返回可验证报告三件事。默认优先 Codex，含桌面应用常见内置路径。若 CLI 不存在，按 [OpenAI 官方安装说明](https://developers.openai.com/codex/cli/) 安装兼容版本。用户已有 Kimi Code 且明确选择时执行 `LIVE_ENGINE=kimi /bin/zsh setup.command`。只在模型验证通过时记住选项，不代填凭据、不过问密钥。登录或系统审批让本人完成。失败就按日志定位具体依赖或运行时，不把“已安装”说成“已可用”。
4. 跑 `.venv/bin/python -B -m unittest -q test_live`。打开本项目的代看总览.html，在有表格应用时也打开直播任务.xlsx。交代本地项目位置、以后如何直接说需求、首次需要的权限。配置完成即可，不启动真实场次。安装中仅使用自带虚构样本。外部服务的模拟核验不等于真实直播测试。

## 日常接手

读取项目技能 `.agents/skills/live-review-mac/SKILL.md`。新对话也按它执行。用户说同一时间看多个直播时用同一批次录入，不能逐个等前一场结束。对话和表格都由 live.py 统一登记。只有已明确要求的场次可提交。不得把聊天记录、模型日志、真实表格或回放推送到 GitHub。
