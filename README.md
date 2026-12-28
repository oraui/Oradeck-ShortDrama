# OraDeck ShortDrama

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="web/public/brand/oradeck-dark.png">
  <img src="web/public/brand/oradeck-light.png" width="280" alt="OraDeck">
</picture>

[下载 ZIP](https://github.com/oraui/Oradeck-ShortDrama/archive/refs/heads/main.zip) · [English](README.en.md) · [MIT 许可证](LICENSE)

OraDeck 是面向短剧创作者的 AI 工作台，支持从小说、剧本和参考素材起步，完成分集、资产设定、分镜设计、图像与视频生成、剪辑和导出。

## 功能

- **从故事到剧本**。导入 TXT、Markdown、Word、PDF，或直接粘贴正文，按集管理故事与制作进度。
- **管理角色和素材**。维护角色三视图、换装、专属音色、场景和道具，可在分镜间复用。
- **制作分镜与视频**。在故事板或无限画布里检查人物站位、镜头和参考素材，生成图片与视频片段。
- **编辑和导出**。使用多轨时间线编排视频、配音、音乐与字幕。重制、精修和多语种译制功能取决于所配置的服务。

工作台提供分镜镜头设计、前后镜衔接、角色与服装参考、台词时长处理，以及部分视频任务的提交和恢复诊断。不同模型和平台能提供的功能，以各自配置和能力为准。

## 快速开始

准备 **uv（Python 3.12+）**、**Node.js 22.12+ 和 npm**。要使用抽帧、剪辑和合成导出，请安装 **FFmpeg** 并加入 `PATH`。

```bash
git clone https://github.com/oraui/Oradeck-ShortDrama.git
cd Oradeck-ShortDrama
```

也可以在仓库页面选择 **Code → Download ZIP**，解压后进入源码目录。

| 系统 | 启动方式 |
| --- | --- |
| Windows | 双击 `start.bat`，或在 PowerShell 执行 `.\start.bat` |
| macOS / Linux | 执行 `bash start.sh` |

启动脚本会从 `.env.example` 创建本地 `.env` 并安装依赖。浏览器访问 `http://localhost:3000`，默认本地管理员为 `admin`，初始密码为 `123456`。如需更换，请在首次启动前编辑 `.env` 中的 `SUPER_ADMIN_USERNAME` 和 `SUPER_ADMIN_PASSWORD`。

### 创建第一个项目

1. 打开 **模型配置**，连接自己的模型服务。为要使用的文本、图像或视频能力选择可用模型。
2. 打开 **短剧制作 → 小说原文**，上传文件或粘贴文本，然后创建项目。
3. 检查分集、角色与场景，制作故事板。确认人物、台词和参考素材后生成片段，再在剪辑器中合成导出。

## Docker 自托管

需要 Docker 和 Compose 插件。在源码目录执行以下命令，Windows 上可用 `Copy-Item .env.example .env` 代替 `cp`。首次启动前在 `.env` 设置自己的管理员账号及强密码。

```bash
cp .env.example .env
docker compose up -d --build
docker compose ps
```

默认访问 `http://localhost:8080`。可用 `docker compose logs -f backend` 查看后端日志，使用 `docker compose down` 停止服务。Compose 将 `data/` 和 `media/` 挂载到宿主机。对外提供服务时，请配置 HTTPS、访问控制和适用的主机设置。

## 数据、更新与排查

| 位置 | 内容 |
| --- | --- |
| `data/` | 项目数据库、创作会话和部分导出文件 |
| `media/` | 上传及生成的图片、音频、视频等素材 |
| `.env` | 运行配置和服务凭据 |
| `logs/` | 本地运行日志（如已生成） |

更新前备份 `data/`、`media/`、`.env`。Git 克隆版可以用 `git pull --ff-only` 更新源码，再用启动脚本重启。若 `web/package-lock.json` 有变更，在 `web/` 运行 `npm ci` 后重启。Docker 版更新后再次执行 `docker compose up -d --build`。

ZIP 用户可下载新版、解压到新目录，再恢复备份的数据和配置。公开仓库通过 `main` 发布源码快照，使用 Git 或 ZIP 更新。

- **打不开工作台**。确认后端和前端启动窗口均在运行，检查 `3000` 和 `9000` 端口是否被占用。
- **模型不可用**。在模型配置页检查平台授权、模型类型、额度和测试连接结果。
- **视频导出失败**。确认 `ffmpeg -version` 和 `ffprobe -version` 能正常运行。

更多平台说明见 [本地使用说明](本地使用说明.md)。

## 开发与反馈

后端为 FastAPI，前端为 Vue 3、TypeScript 和 Vite。后端代码主要在 `api/`、`controllers/`、`services/`，前端在 `web/`，创作提示词和技能包在 `prompts/`，后端测试在 `test/`。

```bash
uv sync --frozen --dev
uv run pytest --no-cov test/test_api/test_diagnostics.py
npm --prefix web ci
npm --prefix web test
npm --prefix web run build
```

反馈此维护版的问题时，请提供系统版本、启动方式、仓库提交版本、复现步骤和脱敏日志。[提交 Issue](https://github.com/oraui/Oradeck-ShortDrama/issues/new)

## 许可证

项目使用 [MIT License](LICENSE)。原始版权和第三方声明见 [NOTICE.md](NOTICE.md)。请使用有权处理和发布的小说、角色、声音、音乐与视频素材。
