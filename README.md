# pairwise-richpaste-image-inline

## 领域

应用开发

## 主题

富文本粘贴内联图片

## 说明

尺寸按容器约束、光标按插入位置后、实例按独立副本。

## 目录

- `web/__init__.py`
- `web/richpaste.py`：15 个待实现函数，当前全部抛出 `NotImplementedError`
- `tests/test_richpaste.py`：15 个参数化用例
- `conftest.py`：把仓库根目录加入 `sys.path`

## 运行

```bash
python -m pytest -q
```

初始状态：15 个用例全部失败。

## 实现说明

`web/richpaste.py` 已实现全部 15 个入口（纯标准库、确定性输出），六条修复
纲领与入口一一对应，每个核心入口在 `fn(1)` 演示模式下返回
`legacy`（旧实现对照）/ `fixed`（修复证据）/ `checks` 结构化报告：

| 症状 | 修复纲领 | 入口与引擎机制 |
|---|---|---|
| 原图尺寸插入撑破编辑列，正文被挤出可视区 | 尺寸按容器约束 | `rpi_size_constrain` + `constrain_size`（等比 contain 进容器宽/高，`max-width:100%`，小图不放大） |
| 粘贴后光标停在图片前，输入跑到图片上方 | 光标按插入位置后 | `rpi_caret_after` + `insert_run_at_caret`（文本 run 切分后光标落到被插节点之后的宿主） |
| 删图后空行删不掉，退格只移动光标 | 空行按结构清理 | `rpi_emptyline_clean` + `clean_empty_blocks` / `backspace_at_caret`（孤儿 paste-host 回收、连续空段折叠、退格合并） |
| 同图两贴共享引用，删一处两处皆失 | 实例按独立副本 | `rpi_instance_copy` + `IdGen`/`make_image_node`（每实例独立 id 与 src，内容存储仅按哈希共享不可变副本并计数） |
| 上传失败占位块永驻、文档被重载荷撑大 | 失败按占位替换 | `rpi_fail_replace` + `apply_upload_failure`（重载荷剥离到重试队列，占位替换为紧凑失败块 + 重试入口） |
| 上传成功后占位不回填/重复追加 | 上传按结果回填 | `rpi_upload_fill` + `apply_upload_result`（按 upload_id 原地替换为结果图片，尺寸再约束，幂等） |

生命周期入口 `load/build/render/validate/metrics/audit/fallback/determinism/replay`
共享一个 17 事件的 canonical 重放脚本（`RichPasteEditor`），终态六项需求
核验全部通过；`python web/richpaste.py` 可跑模块内迷你自检。

## 验证

```bash
python -m pytest -q                      # 15 契约用例 + tests/test_richpaste_behavior.py（共 74 passed）
python3 -I /home/zhangfeng/feedback/richpaste_selfcheck/behavior_check.py   # 66 项独立自检 ALL PASS
python3 -I web/richpaste.py              # 15 入口 + canonical 重放自检 ALL PASS
```

