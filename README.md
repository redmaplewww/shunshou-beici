# 顺手背词（WordPause）· Windows 版

在 **AGY（Antigravity）** 和 **ZCode** 任务执行时，自动在对话输入框上方浮出一张轻量单词卡——**顺手背一个词，不打断思路**。同时提供本机网页学习端（`http://127.0.0.1:4173/`）、内置 70,588 词英日考试词库、**「音乐拾词」** 歌单/歌词/文本生词提取、多模式练习与 Anki 导出。

> 双击打包后的 **`顺手背词.exe`** 即可启动，程序常驻 Windows 系统托盘。关闭浏览器不影响自动弹词；通过 Windows 命名互斥锁 `Local\WordPause.PopupOwner` 保证单实例运行，杜绝重复双弹窗。

## 主要功能

### 1. 发送即弹 · 桌面附属词卡
- AGY 或 ZCode 开始执行新一轮对话时，词卡自动贴着输入框上方滑入；切换应用或会话自动收起，任务完成后不残留。
- **看词模式严格不抢焦点**（`WS_EX_NOACTIVATE`），键盘焦点始终留在编辑器中。
- 支持直接在浮窗内 **标熟（斩词）**、**星标收藏**、**切换多例句**、**整句朗读**，并同步显示 **彩色分级/考试/高频/错题/自定义标签**。
- 顶部提供 **`看 / 拼 / 听 / 填`** 四模式切换；仅在主动点击练习输入框时临时允许打字，检查或关闭后立即恢复不抢焦点。

### 2. 单词书（词书库 + 我的词书）
- **内置 14 本词书，共 70,588 词条**：
  - 英语：开发英语、CET-4、CET-6、TEM-4、TEM-8、考研英语、IELTS、TOEFL、GRE
  - 日语：JLPT N5 / N4 / N3 / N2 / N1（按假名整理，含中文释义与双语例句）
- 支持按整本、100 词一组或任意起止序号划分范围，支持顺序/乱序，各书独立保存进度。
- **「我的词书」书架化管理**：与词书库统一封面卡片展示，支持：
  - 按语言独立选择 **跳过难度等级**（日语：`N5~N2 及以下`；英语：`基础 / 中级 / 进阶 及以下`），未分级词保留，网页与弹窗队列同步生效。
  - **可点击标签分布统计**（`N5`–`N1`、`CET-4`–`GRE` 等）、词条检索、收藏筛选与删除词书。

### 3. 音乐拾词（独立顶部导航）
- **网易云歌单导入**：粘贴歌单链接自动抓取歌曲与歌词提取词条。
- **本地歌词 / 文件夹导入**：支持 `M3U / M3U8 / JSON / CSV / LRC / TXT` 及文件夹批量选入 LRC。
- **文本 / 字幕提取**：粘贴英文/日文文章、台词或字幕（上限 1 MB）一键抽词。
- 提取时自动记录最多 **5 条不同例句**，优先按出现歌曲数和频次排序。

### 4. 学习、练习与数据管理
- **四种练习模式（网页 + 桌面浮窗双端）**：`看词`、`拼写`、`听写`、`例句填空`。英语忽略大小写，日语同时接受汉字词头与假名读音。
- **日语防剧透注音**：翻面前默认隐藏假名，点击「查看释义」后在释义区正上方以 `<ruby>` 注音展示（纯假名同形词自动省略）。
- **熟词（斩词）**：标题栏右上角（翻面前即可点，网页快捷键 `4` / `S`）一键移出队列，可在「复习计划 → 已斩词」随时恢复。
- **收藏与自定义标签**：支持星标收藏和每词最多 8 个自定义标签，复习计划、错题本和我的词书均可按收藏/标签筛选。
- **每日目标与统计**：侧边栏每日目标进度环（可在「弹窗设置」自定义 1–500 词）、**近 12 周学习热力图**、**未来 7 天待复习预警**。
- **稳定神经语音 + 本地缓存**：采用 `edge-tts`（日语 `ja-JP-NanamiNeural` / 英语 `en-US-JennyNeural`），MP3 缓存在 `%LOCALAPPDATA%\WordPause\tts-cache\`，离线或异常时自动回退系统语音 / 浏览器 `speechSynthesis`。
- **多格式导出**：支持将错题本、收藏、已斩词、当前范围或指定歌单词书导出为 **Anki TXT / CSV（UTF-8 BOM）/ Markdown**。

## 快捷键（网页端「今日学习」）

| 按键 | 作用 |
| --- | --- |
| `Space` / `Enter` | 查看释义 / 提交拼写检查 |
| `R` | 播放单词发音 |
| `1` / `2` / `3` | 再看（10 分钟）/ 模糊（1 天）/ 记住了（1→3→7→14→30→60 天） |
| `4` / `S` | 标记为熟词（翻面前也可用） |
| `Esc` | 退出自主复习，返回主队列 |

## 从源码运行与打包

需要 **Windows 10/11** 与 **Python 3.10+**。

```powershell
python -m pip install -r requirements.txt
python -B bridge.py --open
```

调试网页端而不接管桌面弹窗（避免干扰正在运行的实例）：

```powershell
python -B bridge.py --no-popup --port 14173 --data-dir .\dev-data --open
```

运行全部回归测试：

```powershell
python -B -m unittest discover -v
```

打包 Windows 单文件可执行程序（需要 PyInstaller 6）：

```powershell
.\build.ps1
```

日常学习数据保存在 `%LOCALAPPDATA%\WordPause\study.sqlite`，不在仓库内。

## 词库来源与许可

- 日语词库整理自 [NEW-JLPT](https://github.com/firavoyage/_anki-jlpt-decks)（CC BY-NC 4.0，**限非商业使用**）与 [Japanese-Chinese-thesaurus](https://github.com/lxl66566/Japanese-Chinese-thesaurus)（Unlicense）。
- 英语词库整理自 [KyleBing/english-vocabulary](https://github.com/KyleBing/english-vocabulary)（BSD-3-Clause）。
- 歌词分词使用 SudachiPy + SudachiDict Core。完整署名与许可证见 [sources.txt](sources.txt) 与仓库内 `*.LICENSE` 文件。
- 实现细节与桌面检测机制见 [DESIGN.md](DESIGN.md)。
