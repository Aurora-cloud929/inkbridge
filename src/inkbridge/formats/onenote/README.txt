InkBridge · StarNote 手写笔记导入 OneNote

1. 在安装了 Windows 桌面版 OneNote 的电脑上，把整个 ZIP 解压到本地可写文件夹，例如 D:\InkBridge\试用。不要在压缩包窗口内运行。只使用自己转换、来源可信的导入包。
2. 双击 Import.cmd。先逐页校验文件和 Windows 墨迹，再通过 OneNote 在解压目录创建带随机后缀的新 .one 分区。原始 .note 无需复制到 Windows。无需 Python，无需管理员权限。
3. 每一页写入后程序向 OneNote 回读并核对笔画和图片数量。若中断，已写入的页面会保留。请核对进度，重复运行会另建分区。不要把仅通过预检或部分成功当成完成。
4. 在 OneNote 打开新分区，用套索移动一笔，再用笔划橡皮擦擦掉一笔并撤销。对照原稿检查底图对齐、线宽、压感和荧光笔。确认后可自行移入自己的同步笔记本，在 Mac 等设备上查看和编辑。

每个 one:InkDrawing 中是可独立解码的 ISF 笔画。PDF 背景按页渲染成图片，插图是单独的图片对象，旋转已应用于图片像素。笔刷外观会有差异。此版本不做 OCR，未解析的文字框、图层、模板图案、录音等不会变成可编辑对象。保留原始 .note。inkbridge-onenote.json 记录原页码、笔画、点数、图片和警告。

可选命令（在解压目录的 Windows PowerShell 中执行）
.\Import-OneNote.ps1 -ValidateOnly
仅用 Windows 墨迹引擎预检，不写入 OneNote。

.\Import-OneNote.ps1 -CurrentSection
仅在本地分区功能不可用，且你确定要写入当前分区时使用。先在桌面版 OneNote 选中一个专用空白分区，核对显示的分区名称后输入 ADD。只追加新页，不覆盖旧页。该分区可能自动同步到云端，重复执行会产生重复页。

若系统策略阻止脚本，请先核对来源及安全策略，不要关闭系统安全防护。Mac 版、网页版和移动版无法直接执行导入脚本。此包是转换中间产物，不能通过将 ZIP 改名为 .one 来使用。
