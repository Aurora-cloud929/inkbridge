# InkBridge

**无损 20 向可编辑手写笔记互转工具 + 通用 AI Agent Skill**
**Lossless 20-Way Editable Handwriting Notebook Converter & Universal AI Agent Skill**

> **华为笔记 (`.hinote`) ↔ GoodNotes 6 (`.goodnotes`) ↔ Notein 一笔记 (`.in`) ↔ StarNote (`.note`) ↔ OneNote (`.onenote.zip` / `.one`)**
> 全部 **5 种主流手写格式、20 个互转方向** 现已打通统一闭环：保留 **压感矢量笔迹**（可套索、可橡皮擦、可改色） + **原生可编辑浮动图片** + **底图完整对齐**（前 4 种格式互转保持无损矢量 PDF 底图，OneNote 方向自动完成 ISF 矢量墨迹编解码与底图转换）。

---

## OneNote 双向可编辑墨迹互转（已融入 5 格式 20 向大循环）

**v0.3.0 起，OneNote 不再限于单向导出**——华为笔记、GoodNotes 6、Notein、StarNote **任意格式均可转成 OneNote 可编辑 ISF 手写墨迹**，OneNote 导入包（`.onenote.zip`）及标准 OneNote 页面 XML 也可**反向转回任意其他 4 种格式**，完整跑通 5 跳闭环。

```bash
# 安装 PDF 底图与图片处理可选依赖
python3 -m pip install -e '.[onenote]'

# 任意格式 -> OneNote 可编辑墨迹导入包（默认 single 连续单页排版，也支持 --onenote-layout split 逐页）
inkbridge convert "高数笔记.hinote" --to onenote -o "高数笔记.onenote.zip" --json
inkbridge convert "课堂.goodnotes" --to onenote --pages 1-5 -o "课堂.onenote.zip" --json

# OneNote 导入包 / OneNote XML -> 任意其他 4 种手写格式
inkbridge convert "高数笔记.onenote.zip" --to goodnotes -o "高数笔记.goodnotes" --json
inkbridge convert "高数笔记.onenote.zip" --to hinote -o "高数笔记.hinote" --json
inkbridge convert "高数笔记.onenote.zip" --to starnote -o "高数笔记.note" --json

# 批量转换整个文件夹（自动识别全部 5 种格式）
inkbridge batch "原稿目录" --to onenote --recursive -o "输出目录" --json
```

在 **Mac / Linux** 上导出为 `.onenote.zip` 导入包后，解压到 Windows 本地文件夹双击 `Import.cmd` 即可通过桌面版 OneNote 生成原生 `.one` 分区；在安装了 **Windows 桌面版 OneNote** 的电脑上，可直接指定 `-o "课堂.one"` 一步输出原生分区文件：

```powershell
inkbridge convert "课堂.note" --to onenote -o "课堂.one" --json
```

- **笔迹保真**：墨迹以微软 ISF 原生矢量格式按笔编码/解码，压感归一到 `0–1023`，颜色、笔宽、荧光笔透明叠加完整保留，导入 OneNote 后可套索移动、单笔擦除和改色。
- **排版模式**：默认 `--onenote-layout single` 将多页平滑拼接到 OneNote 连续长页（自动按页数与体积分片，避免超大课件触发同步限制）；也可指定 `--onenote-layout split` 一页对应一个 OneNote 页面。
- **结构校验**：`inkbridge verify` 会校验包内 XML、ISF 笔画/点数、SHA-256 与图片数量；在 Windows 上也可通过 `Import-OneNote.ps1 -ValidateOnly` 预检 WPF 墨迹解码。

## 核心能力矩阵 / 20-Way Fidelity Matrix

| 源格式 ↔ 目标格式 | 压感矢量笔迹<br>Pressure Vector Strokes | 原生可编辑图片<br>Native Editable Images | 页面底图<br>Page Backgrounds |
| --- | :---: | :---: | :---: |
| **华为笔记 `.hinote` ↔ GoodNotes 6 `.goodnotes`** | ✅ | ✅ | ✅ 无损矢量 PDF |
| **华为笔记 `.hinote` ↔ Notein `.in`** | ✅ | ✅ | ✅ 无损矢量 PDF |
| **华为笔记 `.hinote` ↔ StarNote `.note`** | ✅ | ✅ | ✅ 无损矢量 PDF |
| **GoodNotes 6 `.goodnotes` ↔ Notein `.in`** | ✅ | ✅ | ✅ 无损矢量 PDF |
| **GoodNotes 6 `.goodnotes` ↔ StarNote `.note`** | ✅ | ✅ | ✅ 无损矢量 PDF |
| **Notein `.in` ↔ StarNote `.note`** | ✅ | ✅ | ✅ 无损矢量 PDF |
| **以上任意 4 种格式 ↔ OneNote (`.onenote.zip` / `.one`)** | ✅ 微软原生 ISF | ✅ 独立可编辑对象 | ✅ 高清底图对齐 |

> **StarNote (`.note`) 技术说明**：
> - **真压感 + 单图层原生可编辑**：已破译并实机验证 StarNote 采样点 `f4` 的大端序 `>bbH` 布局（`int8 tilt_x, int8 tilt_y, uint16 pressure 0..32767`）及压感钢笔类型 `kind=5`（圆珠笔 `kind=2`）；默认写入单图层 `layer=0`（图片置于底层、墨迹在上层），导入 StarNote 后即可直接套索拖动、改色与擦除。
> - **已删除记录与空封面过滤**：读回 `.note` 时自动跳过已删除页面（`field 5 != 0` / `note_info field 44`）、已删除图元（`field 15 != 0`）、`stash/` 撤销历史归档以及无用户内容的自带封面页（`cover_*.svg`）。
> - **已知轻微边界**：写入 `.note` 时笔迹时间戳按 10ms 间隔合成（不保留音频同步）；PDF 仅保留可见矢量与文字内容，交互式表单、注释、链接不作保证。

- **双形态交付**：
  1. **普通工具**：Python 包 / CLI (`inkbridge`) / 桌面图形界面 (`inkbridge-gui`) / GitHub Actions 自动打包的 **Windows `.exe`、macOS `.app`、Linux 二进制**。
  2. **通用 AI Skill**：内置标准 `SKILL.md` 与 `AGENTS.md`，支持 **Antigravity (`agy`)**、**Codex**、**DeepSeekharness**、**OpenCode**、**Claude Code** 一键发现与 `--json` 确定性调用。

---

## 快速开始 / Quick Start

### 方式 1：直接下载桌面版 / 独立可执行程序（无需 Python）
前往本仓库 **Releases** 页面下载对应平台包：
- **Windows**：`InkBridge-GUI-windows-x64.exe`（图形界面）或 `inkbridge-windows-x64.exe`（命令行）
- **macOS**：`InkBridge-GUI-macos-arm64.app.zip`（桌面 App）或 `inkbridge-macos-arm64`（命令行）
- **Linux**：`InkBridge-linux-x64.tar.gz`

### 方式 2：Python / CLI 安装
需要 Python 3.9+，核心仅依赖一个纯 Python 包 `pypdf`：

```bash
git clone https://github.com/Aurora-cloud929/inkbridge.git
cd inkbridge
pip install -e .
```

#### 命令行用法 / CLI Usage
```bash
# 查看笔记结构（页数、笔画、图片、PDF 底图）
inkbridge inspect my_note.hinote

# 单文件互转（自动识别源格式，--to 支持 goodnotes / hinote / notein / starnote）
inkbridge convert my_note.hinote --to goodnotes -o my_note.goodnotes
inkbridge convert my_note.goodnotes --to notein -o my_note.in
inkbridge convert my_note.in --to starnote -o my_note.note
inkbridge convert my_note.note --to hinote -o my_note.hinote

# 仅转换指定页码（1-based）
inkbridge convert lecture.hinote --to goodnotes --pages "1,3-10"

# 批量转换整个文件夹（支持递归）
inkbridge batch ./raw_notes --to goodnotes -o ./converted_notes --recursive

# 校验输出文件结构完整性
inkbridge verify my_note.goodnotes

# 启动桌面图形界面
inkbridge gui
```

#### Python API
```python
import inkbridge

result = inkbridge.convert(
    "lecture.hinote",
    target_format="goodnotes",
    output_path="lecture.goodnotes",
)
print(result["stats"], result["verify"])
```

---

## 作为 AI Agent Skill 使用 / Use as an AI Agent Skill

本仓库内置了符合 Agent Skills 规范的指令文件：
- `skills/inkbridge/SKILL.md`（标准 Skill 入口）
- `.agents/skills/inkbridge/SKILL.md`（Antigravity / Codex 工作区自动发现）
- `SKILL.md` & `AGENTS.md`（根目录通用发现）

### 一键安装到本机所有 AI Agent
```bash
./scripts/install_skill.sh
```
该脚本会安装 `inkbridge` CLI 并把 `SKILL.md` 同步到：
- **Antigravity (`agy`)**：`~/.gemini/antigravity/skills/inkbridge/SKILL.md`
- **Codex**：`~/.codex/skills/inkbridge/SKILL.md`
- **DeepSeekharness / OpenCode / 通用**：`~/.agents/skills/inkbridge/SKILL.md`
- **Claude Code**：`~/.claude/skills/inkbridge/SKILL.md`

### Agent 确定性调用示例（`--json`）
```bash
inkbridge inspect "/path/to/note.in" --json
inkbridge convert "/path/to/note.in" --to goodnotes -o "/path/to/out.goodnotes" --json
inkbridge batch "/path/to/folder" --to hinote -o "/path/to/out_dir" --recursive --json
inkbridge verify "/path/to/out.goodnotes" --json
```

---

## 本地打包独立 `.exe` / `.app` / 二进制

```bash
pip install -e ".[dev]"
python scripts/build_binary.py --clean
```
产物会输出至 `dist/`。推送 `v*` Git Tag 时，`.github/workflows/release.yml` 会自动在 Windows / macOS / Linux 上测试并发布全平台可执行文件到 GitHub Releases。

---

## 技术实现亮点 / Format Architecture

InkBridge 通过统一的中间表示（Canonical IR，`src/inkbridge/ir.py`）解耦 4 种底层容器格式，避免 $N^2$ 耦合：

- **华为笔记 `.hinote`**（v1.0.4 / v1.0.6）：完整解析/编码大端序 `PENCILENGINE` 二进制压感笔迹（`B, G, R, A` 浮点色序、折线/直线混合类型）、GZIP `.jhinote` 元数据、浮动图片与多 PDF 底图映射。
- **GoodNotes 6 `.goodnotes`**（Schema 24）：原生读写 Protobuf 事件流（自动过滤 `header field 3 == 1` 已删除记录）、Apple `bv4`/`TPL` 压感矢量笔迹块、原生可编辑 `image_content` 对象、逻辑/物理附件映射及矢量 PDF 页面模板。
- **Notein 一笔记 `.in`**（Room SQLite v33）：严格复刻 Android Room v33 的 32 条 DDL 与校验哈希，支持 `StrokeEntity` 压感 JSON、`ImageEntity` 旋转浮动图、`PdfPaperTheme` / `LocalUriPaperTheme` 及横竖屏画布坐标变换。
- **StarNote `.note`**（Onyx Boox `com.onyx.galaxy.note`，感谢社区贡献者 `@Doureamon`）：原生读写外部大端序点容器（`point/<page>/<page>#<group>#points`，完整编解码 `f4 = >bbH(tilt_x, tilt_y, pressure_15bit)` 真压感）、Shape Protobuf 重复 `field 1`（`kind=5` 压感钢笔 / `kind=2` 圆珠笔 / `kind=19` 浮动图 / 3×3 仿射变换矩阵 / 删除与空封面过滤）、`virtual/page/pb` 及 `import_pdf` 原生 PDF 底图绑定。
- **无损矢量 PDF 拼版**（`pypdf`）：当源画布与 PDF 页面纵横比不一致（如笔记页留白批注区）时，通过纯矢量 `merge_transformed_page` 居中对齐，绝不栅格化。

---

## 运行测试 / Running Tests

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
# or
pytest -v
```

## License

[MIT License](LICENSE)
