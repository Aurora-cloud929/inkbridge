# InkBridge

**无损 12 向可编辑手写笔记互转工具 + 通用 AI Agent Skill**
**Editable 12-Way Handwriting Notebook Converter & Universal AI Agent Skill**

> **华为笔记 (`.hinote`) ↔ GoodNotes 6 (`.goodnotes`) ↔ Notein 一笔记 (`.in`) ↔ StarNote (`.note`)**
> 全部 4 种格式、12 个方向均保留：**原生可编辑矢量笔迹**（可套索、可橡皮擦、可改色） + **原生可编辑浮动图片**（可移动、缩放、旋转） + **无损矢量 PDF 底图**（按画布比例居中对齐，页边批注零裁切）。

---

## 核心能力矩阵 / 12-Way Fidelity Matrix

| 源格式 → 目标格式 | 矢量笔迹<br>Vector Strokes | 原生可编辑图片<br>Native Editable Images | 无损矢量 PDF 底图<br>Vector PDF Backgrounds |
| --- | :---: | :---: | :---: |
| **华为笔记 `.hinote` → GoodNotes 6 `.goodnotes`** | ✅ 含压感 | ✅ | ✅ |
| **华为笔记 `.hinote` → Notein `.in`** | ✅ 含压感 | ✅ | ✅ |
| **GoodNotes 6 `.goodnotes` → 华为笔记 `.hinote`** | ✅ 含压感 | ✅ | ✅ |
| **GoodNotes 6 `.goodnotes` → Notein `.in`** | ✅ 含压感 | ✅ | ✅ |
| **Notein `.in` → GoodNotes 6 `.goodnotes`** | ✅ 含压感 | ✅ | ✅ |
| **Notein `.in` → 华为笔记 `.hinote`** | ✅ 含压感 | ✅ | ✅ |
| **华为笔记 `.hinote` → StarNote `.note`** | ⚠️ 矢量无压感 | ✅ | ✅ |
| **GoodNotes 6 `.goodnotes` → StarNote `.note`** | ⚠️ 矢量无压感 | ✅ | ✅ |
| **Notein `.in` → StarNote `.note`** | ⚠️ 矢量无压感 | ✅ | ✅ |
| **StarNote `.note` → 华为笔记 `.hinote`** | ⚠️ 矢量无压感 | ✅ | ✅ |
| **StarNote `.note` → GoodNotes 6 `.goodnotes`** | ⚠️ 矢量无压感 | ✅ | ✅ |
| **StarNote `.note` → Notein `.in`** | ⚠️ 矢量无压感 | ✅ | ✅ |

> **StarNote (`.note`) 说明与已知边界**：
> - **双向可编辑**：现已支持完整读取与写入 `.note` 归档，与其他 3 种格式构成完整 12 向互转闭环，且自动过滤已删除页面（`field 5 != 0` / `note_info field 44`）和已删除图元（`field 15 != 0`）。
> - **压感不保真**：点记录中第四个 opaque 字段语义未知，写入时复用已验证的原生编码序列、读回时采用标称均匀压感，因此经过 `.note` 的路径不保留压感差异；笔迹时间戳按 10ms 间隔离散合成。
> - **图层固定**：写入 `.note` 时图片统一置于图层 1（`id=0`）、墨迹置于图层 2（`id=1`），不保留源文件图片/墨迹交错层级；PDF 仅保留可见矢量与文字内容，表单、注释、链接不作保证。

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
- **StarNote `.note`**（Onyx Boox `com.onyx.galaxy.note`，感谢社区贡献者 `@Doureamon`）：原生读写外部大端序点容器（`point/<page>/<page>#<group>#points`）、Shape Protobuf 重复 `field 1`（type 2 墨迹 / type 19 浮动图 / 3×3 仿射变换矩阵 / 删除标记过滤）、`virtual/page/pb` 及 `import_pdf` 原生 PDF 底图绑定。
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
