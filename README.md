# pairwise-smooth-scroll-inertia

## 领域

应用开发

## 主题

自绘平滑滚动与惯性

## 说明

步长按设备类型、惯性按事件合并、动画按打断接管。

## 目录

- `desktop/__init__.py`
- `desktop/smoothscroll.py`：15 个待实现函数，当前全部抛出 `NotImplementedError`
- `tests/test_smoothscroll.py`：15 个参数化用例
- `conftest.py`：把仓库根目录加入 `sys.path`

## 运行

```bash
python -m pytest -q
```

初始状态：15 个用例全部失败。
