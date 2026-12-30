# photo-rename

一个照片批量改名命令行小工具：按拍摄日期和事件关键词，把 `IMG_0001.jpg` 这类文件名整理成 `2026-12-30_家庭聚餐_001.jpg`。

**默认只预览，不改动任何文件；确认后加 `--apply` 才真正改名。** 改名遇到重名会跳过，不覆盖；成功改名后会在照片文件夹里生成一份隐藏的 JSON 改名记录，可以按记录安全回滚。

## 功能

- **默认预览**：不加 `--apply` 时只打印“旧名 → 新名”计划，不修改文件，也不写改名记录。
- **命名格式**：`YYYY-MM-DD_事件_序号.扩展名`；不传 `--event` 时是 `YYYY-MM-DD_序号.扩展名`，例如 `2026-12-30_001.jpg`。
- **日期来源**：优先读取 EXIF 拍摄时间（`DateTimeOriginal`），读不到时退回文件修改时间；预览里会标明每张照片用的是哪种来源。
- **按时间排序编号**：同一天的照片按拍摄时间从早到晚排序，序号从 `001` 开始；扩展名统一为小写。
- **重名不覆盖**：目标文件已存在就跳过；执行时会再检查一次，即使冲突文件是在预览之后才出现的，也不会覆盖。
- **已规范文件保持不动**：已经符合当前日期和事件命名规则的文件会标为“无需修改”，并保留它们占用的序号，新照片继续使用未占用的最小序号。
- **可回滚**：真正改名成功后生成 `.photo-rename-log-时间.json`；`--rollback` 默认只预览，加 `--apply` 才恢复原名，回滚同样不覆盖已有文件。
- **零第三方运行时依赖**：只需要 Python 3.10 或更高版本。

## 命名规则与处理范围

### 日期

- 优先从文件内容里读取 EXIF 拍摄时间：支持 JPEG、PNG（`eXIf` 块）、WebP（`EXIF` 块）、TIFF，以及部分采用 TIFF 结构的 RAW 文件。
- 读取顺序为 EXIF 的 `DateTimeOriginal`（0x9003）→ `DateTimeDigitized`（0x9004）→ IFD0 的 `DateTime`（0x0132）。
- 读不到 EXIF 时（例如 HEIC/HEIF、GIF、BMP、AVIF，或者 EXIF 被清除、文件本身不是真实图片），使用文件修改时间兜底。
- 日期按本地时间取 `YYYY-MM-DD`，只用于命名和排序，不修改文件时间。

### 序号、事件和扩展名

- 序号按“日期”分别计数，从 `001` 开始；同一天按“拍摄时间（或文件修改时间）+ 原文件名”排序后依次编号。
- `--event` 可选，例如 `--event 家庭聚餐` 会得到 `2026-12-30_家庭聚餐_001.jpg`；不传就是 `2026-12-30_001.jpg`。
- 事件关键词里的空格和文件名非法字符（`/ \ : * ? " < > |` 及对应全角字符）会替换成下划线，连续下划线合并，首尾的下划线和点会去掉；清理后为空会报错。
- 扩展名统一转成小写，例如 `IMG_0001.JPG` → `2026-12-30_001.jpg`。

### 处理范围与安全规则

- 只处理给定文件夹**第一层**的普通照片文件，不递归子文件夹。
- 跳过隐藏文件和隐藏目录（`.` 开头）、符号链接、0 字节文件和非照片文件。
- 已符合当前命名规则的文件（日期、事件、三位以上序号、小写扩展名都匹配）保持不动并保留序号。
- 目标路径已存在时标为“将跳过”，执行时不会覆盖；如果源文件在预览后消失或类型变化，也会跳过。
- 改名使用“先创建硬链接再删除旧文件名”的方式，保证“目标不存在才创建”在文件系统层面是原子的；遇到不支持硬链接的文件系统时退回检查后再改名。

## 安装

需要 Python 3.10 或更高版本。

```bash
git clone https://github.com/2109588316/photo-rename.git
cd photo-rename

python3 -m venv .venv
source .venv/bin/activate  # Windows 使用 .venv\Scripts\activate

python -m pip install -e .
```

安装完成后可以直接使用 `photo-rename` 命令，也可以用 `python -m photo_rename`。如果只想安装而不改动源码，把 `python -m pip install -e .` 换成 `python -m pip install .` 即可。

## 使用方法

```bash
photo-rename ~/Pictures/2026                     # 只预览，不改名
photo-rename ~/Pictures/2026 --event 家庭聚餐     # 预览带事件关键词的名字
photo-rename ~/Pictures/2026 --event 家庭聚餐 --apply  # 确认后真正改名
photo-rename --rollback "/path/.photo-rename-log-20261230-020117.json"          # 预览回滚
photo-rename --rollback "/path/.photo-rename-log-20261230-020117.json" --apply  # 真正回滚
```

### 命令行选项

| 参数 | 说明 |
| --- | --- |
| `FOLDER` | 要改名的照片文件夹；普通改名模式必填，只处理第一层照片。 |
| `--event KEYWORD` | 可选的事件或地点关键词，例如 `家庭聚餐`、`旅行`。 |
| `--rollback LOG` | 按指定的改名记录回滚；不能和 `FOLDER`、`--event` 同时使用。 |
| `--apply` | 真正执行改名或回滚；不加时只预览。 |
| `-h`, `--help` | 显示帮助信息。 |

退出码：预览成功、执行完成（即使有跳过）返回 `0`；文件夹无效、改名记录无效或读写失败、有文件改名失败或改名记录写入失败返回 `1`；参数用法错误返回 `2`。

## 真实例子

下面的例子只在临时目录里创建几个假照片文件，不会碰真实照片，命令可以直接复制执行。先准备临时目录：

```bash
export DEMO=$(mktemp -d)
python3 - <<'PY'
import os
from datetime import datetime
from pathlib import Path

root = Path(os.environ["DEMO"])
files = {
    "IMG_0001.jpg": (b"fake-jpeg-1", datetime(2026, 12, 30, 9, 0)),
    "IMG_0002.jpg": (b"fake-jpeg-2", datetime(2026, 12, 30, 10, 30)),
    "IMG_0003.jpg": (b"fake-jpeg-3", datetime(2026, 12, 29, 18, 0)),
    "2026-12-29_家庭聚餐_001.jpg": (b"already-named", datetime(2026, 12, 29, 20, 0)),
    "notes.txt": (b"not a photo", datetime(2026, 12, 30, 9, 0)),
}
for name, (content, moment) in files.items():
    path = root / name
    path.write_bytes(content)
    timestamp = moment.timestamp()
    os.utime(path, (timestamp, timestamp))
PY
```

这里故意放了一张已经符合命名规则的 `2026-12-29_家庭聚餐_001.jpg`，以及一个不是照片的 `notes.txt`。

### 第一步：先预览

```bash
photo-rename "$DEMO" --event 家庭聚餐
```

输出（临时路径会因机器而异）：

```text
改名计划（预览模式，不会改动任何文件）
目标文件夹：/tmp/photo-rename-demo.DxnFHx
事件关键词：家庭聚餐
命名格式：YYYY-MM-DD_事件_序号.扩展名

将重命名（3 个）：
  IMG_0003.jpg -> 2026-12-29_家庭聚餐_002.jpg（日期来源：文件修改时间）
  IMG_0001.jpg -> 2026-12-30_家庭聚餐_001.jpg（日期来源：文件修改时间）
  IMG_0002.jpg -> 2026-12-30_家庭聚餐_002.jpg（日期来源：文件修改时间）

无需修改（1 个）：
  2026-12-29_家庭聚餐_001.jpg

提示：确认无误后加 --apply 执行改名；改名成功后会生成可回滚的改名记录。
```

- `2026-12-29_家庭聚餐_001.jpg` 已经符合规则，保持不动并占用序号 `001`，所以 12 月 29 日的 `IMG_0003.jpg` 使用 `002`。
- 12 月 30 日的两张照片按时间排序：`IMG_0001.jpg` 是 `001`，`IMG_0002.jpg` 是 `002`。
- `notes.txt` 不是照片，被忽略。
- 预览结束后，文件都还在原位，也没有生成改名记录。

### 第二步：确认后执行改名

```bash
photo-rename "$DEMO" --event 家庭聚餐 --apply
```

输出：

```text
改名结果
已重命名（3 个）：
  IMG_0003.jpg -> 2026-12-29_家庭聚餐_002.jpg
  IMG_0001.jpg -> 2026-12-30_家庭聚餐_001.jpg
  IMG_0002.jpg -> 2026-12-30_家庭聚餐_002.jpg

无需修改（1 个）：
  2026-12-29_家庭聚餐_001.jpg

完成：重命名 3 个，无需修改 1 个，跳过 0 个，失败 0 个。
改名记录：/tmp/photo-rename-demo.DxnFHx/.photo-rename-log-20261230-020117.json
回滚方式：photo-rename --rollback "/tmp/photo-rename-demo.DxnFHx/.photo-rename-log-20261230-020117.json" --apply
```

改名后的目录里有：

```text
2026-12-29_家庭聚餐_001.jpg
2026-12-29_家庭聚餐_002.jpg
2026-12-30_家庭聚餐_001.jpg
2026-12-30_家庭聚餐_002.jpg
notes.txt
.photo-rename-log-20261230-020117.json   # 隐藏的改名记录
```

改名记录是 UTF-8 JSON，只记录实际改名的文件：

```json
{
  "version": 1,
  "created_at": "2026-12-30T02:01:17+00:00",
  "folder": "/tmp/photo-rename-demo.DxnFHx",
  "renames": [
    {
      "old": "IMG_0003.jpg",
      "new": "2026-12-29_家庭聚餐_002.jpg"
    },
    {
      "old": "IMG_0001.jpg",
      "new": "2026-12-30_家庭聚餐_001.jpg"
    },
    {
      "old": "IMG_0002.jpg",
      "new": "2026-12-30_家庭聚餐_002.jpg"
    }
  ]
}
```

### 第三步：需要时可以回滚

```bash
export LOG="$DEMO/.photo-rename-log-20261230-020117.json"

photo-rename --rollback "$LOG"           # 只预览回滚
photo-rename --rollback "$LOG" --apply   # 确认后恢复原名
```

回滚预览输出：

```text
回滚计划（预览模式，不会改动任何文件）
改名记录：/tmp/photo-rename-demo.DxnFHx/.photo-rename-log-20261230-020117.json
原文件夹：/tmp/photo-rename-demo.DxnFHx

将恢复（3 个）：
  2026-12-30_家庭聚餐_002.jpg -> IMG_0002.jpg
  2026-12-30_家庭聚餐_001.jpg -> IMG_0001.jpg
  2026-12-29_家庭聚餐_002.jpg -> IMG_0003.jpg

提示：确认无误后加 --apply 执行回滚。
```

回滚执行输出：

```text
回滚结果
已恢复（3 个）：
  2026-12-30_家庭聚餐_002.jpg -> IMG_0002.jpg
  2026-12-30_家庭聚餐_001.jpg -> IMG_0001.jpg
  2026-12-29_家庭聚餐_002.jpg -> IMG_0003.jpg

完成：恢复 3 个，跳过 0 个，失败 0 个。
```

回滚时如果当前文件已经不存在，或者原文件名已经被其他文件占用，会跳过并在结果里说明，不会覆盖已有文件。改名记录里保存的是改名时文件夹的绝对路径；如果之后移动了照片文件夹，需要先移回原路径，或手动修改记录里的 `folder`，再执行回滚。改名记录本身是 `.` 开头的隐藏 JSON 文件，后续改名扫描会自动忽略它。

## 开发与测试

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]"
pytest
```

测试全部在临时目录中进行，不会读取真实照片，也不包含私人文件。覆盖合成 JPEG/PNG/WebP/TIFF 的 EXIF 读取（含大小端、XMP 前置段、IFD0 兜底和优先级）、事件关键词清理、按日期/时间编号、无事件命名、EXIF 优先于修改时间、已规范文件保留序号、目标冲突跳过、预览不改动文件、改名记录生成与不覆盖、改名记录写入失败提醒、回滚成功与冲突/缺失跳过、非法改名记录校验、CLI 预览/执行/回滚和退出码。当前测试结果：`57 passed`。

## 项目结构

```text
photo-rename/
├── src/photo_rename/
│   ├── __init__.py        # 包导出
│   ├── __main__.py        # python -m photo_rename 入口
│   ├── cli.py             # 命令行参数、预览/改名/回滚输出
│   ├── core.py            # 命名计划、安全改名、记录与回滚
│   └── exif.py            # 只读提取 JPEG/PNG/WebP/TIFF 的 EXIF 时间
├── tests/
│   ├── helpers.py         # 合成 EXIF 测试文件的小工具
│   ├── test_cli.py
│   ├── test_core.py
│   └── test_exif.py
├── pyproject.toml
└── README.md
```
