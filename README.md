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
