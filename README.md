# 暗房放大补照单（Flask）

暗房放大相纸时，根据每格目标曝光秒数和若干遮片各自露出的格子，
计算**照光次数最少**、让每格**恰好达标**的补照单；操作者按实际
遮片与秒数登记后，网页自动重算补照单。

## 规则

- 相纸分成至多 4×4 格，每格目标为 0～12 的整数秒；
- 至多 8 块遮片，每块遮片勾选其露出的格子（遮片之间允许重叠）；
- 每次选一块遮片照**整秒数**（≥1 秒），它露出的每一格同时累加该秒数；
- 求解目标：在所有格子最终曝光恰好等于目标的前提下，使照光次数最少；
- 实照登记后按剩余量重算；若已无法恰好达标（含某格已超目标），
  提示无解、撤下旧补照单，但完整保留实照记录；
- 已超过目标的格子用红色卡片和“超目标”标签标出。

## 用 Docker Compose 启动

```bash
docker compose up --build
```

浏览器打开 <http://localhost:8000>。状态保存在命名卷
`darkroom-data`（容器内 `/data/state.json`），重启不丢数据。

停止：

```bash
docker compose down
```

## 本地直接运行（无 Docker 时）

```bash
pip install -r requirements.txt
python app/app.py          # 默认 0.0.0.0:8000
# 状态文件可用环境变量 STATE_FILE 覆盖，默认 ./data/state.json
```

## 求解思路（`app/solver.py`）

同一遮片在最优方案里至多使用一次（同一遮片的两次照光可以合并成
一次，步数更少），因此按“使用的遮片数”从小到大枚举遮片子集：

1. 先由实照记录算出每格剩余量 `r[i] = 目标 - 已照`，出现负值即无解；
2. 对每个子集用带回溯的整数搜索，判断是否存在各遮片的非负整数
   秒数使每格恰好等于剩余量；带覆盖可达性剪枝与上界剪枝；
3. 第一个可行子集即照光次数最少的方案，输出其中秒数为正的遮片。

规模上限仅 16 格、8 块遮片、目标 ≤12 秒，枚举与回溯可以即时返回。

## 测试

```bash
# 求解器测试（仅标准库）
python3 -m unittest discover -s tests -p 'test_solver.py' -v

# 路由层测试（需 Flask）
PYTHONPATH=. python3 -m unittest discover -s tests -p 'test_app.py' -v
```

## 目录

```
app/
  app.py        # Flask 路由、状态持久化、输入校验
  solver.py     # 最少照光次数求解器（纯标准库）
  templates/
    index.html  # 单页界面
tests/          # unittest 用例
Dockerfile
docker-compose.yml
requirements.txt
```
