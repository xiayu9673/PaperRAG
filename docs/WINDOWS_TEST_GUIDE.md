# Windows 10 / 11 三阶段测试与验收指南

> 本文档面向在 macOS（如 16GB RAM / 256GB SSD 剩余空间约 21GB 的开发机）完成 Windows 跨平台代码后，按 **「GitHub Actions 免费自动化兜底 → Google Cloud 按需 VM 测安装与界面 → 真机 Win11 最终复核」** 三步低成本验收的完整操作清单。

---

## 一、阶段一：GitHub Actions `windows-latest` 全量单测（免费、免折腾）

仓库已内置 [`.github/workflows/ci.yml`](../.github/workflows/ci.yml)，在 `windows-latest` 与 `macos-latest` 双矩阵下自动执行：
1. `uv sync --python 3.12` 安装全部依赖；
2. `HF_HUB_OFFLINE=1` + `PYTHONUTF8=1` 运行 `uv run pytest -v`（覆盖路径斜杠、Windows 保留文件名 `CON/NUL`、UTF-8 编码、`.ico` 图标生成、`install.ps1` UTF-8 BOM 与语法解析、`platform_utils` 跨平台适配及 FastAPI/Starlette 全接口）；
3. 自动校验 `scripts/build_windows_app.py --ico-only` 与 `install.ps1` PowerShell AST 语法无报错。

**触发方式**：在终端把最新代码 `git push` 到 GitHub 后，打开仓库的 **Actions** 页签即可查看 `Pytest (windows-latest)` 是否全绿。

---

## 二、阶段二：Google Cloud（\$300 赠金）按需开关机 Windows VM

仅在需要完整走一遍 **Windows 环境部署、Edge `--app` 单窗打开、资源管理器定位与 RapidOCR 识别** 时临时开机；**测完立刻点 STOP 停机**，几乎不消耗赠金。

### 1. 创建按需测试虚拟机（推荐配置）
在 GCP 控制台或本机终端执行（建议区域：`asia-east1-b` 台湾或 `asia-northeast1-a` 东京，机型：`e2-standard-4` 4 核 16GB，足够跑本地向量+精排）：

```bash
gcloud compute instances create paperrag-win-test \
  --zone=asia-east1-b \
  --machine-type=e2-standard-4 \
  --image-family=windows-2022 \
  --image-project=windows-cloud \
  --boot-disk-size=50GB \
  --boot-disk-type=pd-balanced
```

### 2. 重置密码并用 Microsoft Windows App（Mac 版 RDP 客户端）登录
1. 在 GCP Console → Compute Engine → VM instances 找到 `paperrag-win-test`，点击 **Set Windows password** 记录用户名与密码；
2. 用 Mac App Store 免费的 **Windows App**（原 Microsoft Remote Desktop）连接公网 IP；
3. 若提示端口测试，在 Windows 浏览器里先用 `git clone` 或共享盘把 `PaperRAG` 目录放进 `C:\PaperRAG`。

### 3. 在云端 Windows 内实测要点
1. 双击 **`双击安装_Windows.bat`**，确认：
   - 终端中文无乱码（UTF-8）；
   - 自动装好 `uv`、Python 3.12、`win-ocr`（RapidOCR ONNX）与本地向量/精排模型；
   - 桌面生成带展开卷轴图标的 **`个人rag知识库`** 快捷方式并直接弹出独立 Edge 窗口。
2. 在工作台内测试：
   - 点「在 资源管理器 打开」能否直接定位到子库文件夹；
   - 删除一份测试文件，确认提示与系统 **回收站** 一致，且能真正移入回收站；
   - 挂载外部目录时点「选择文件夹…」，确认弹出原生文件夹选择框且中文路径不乱码；
   - 测试一份纯扫描件 PDF 的「本地离线 OCR（RapidOCR ONNX 隐私安全引擎）」。
3. 浏览器安装 Chrome/Edge 扩展，验证抓取页面并接管下载目录 `C:\Users\<用户>\Downloads` 后自动移入回收站。

### 4. ⚠️ 测完务必立即停机（防止持续计费）
```bash
gcloud compute instances stop paperrag-win-test --zone=asia-east1-b
```
（彻底不用后执行 `gcloud compute instances delete paperrag-win-test --zone=asia-east1-b` 删除。）

---

## 三、阶段三：发版前借真机 Windows 11 十分钟复核清单

由于 GCP 云虚拟机系统为 Windows Server（与普通同学日常用的 Windows 11 家庭版/专业版在字体、SmartScreen 与 Edge 默认策略上略有差异），正式外发前请在真机 Win11 上快速过一遍：

1. 将打包文件夹放到桌面或文档目录，直接双击 **`双击安装_Windows.bat`**（若 Microsoft Defender SmartScreen 弹出「已保护你的电脑」，点击 **更多信息 → 仍要运行**）；
2. 全程不手动敲任何命令行，确认自动安装完成并弹出单窗应用；
3. 重启一次电脑后，验证登录自启后台已就绪、直接双击桌面「个人rag知识库」可在 2 秒内秒开工作台；
4. 在真机 Edge / Chrome 加载 `browser_extension` 验证知网详情页与验证码下载自动入库。
