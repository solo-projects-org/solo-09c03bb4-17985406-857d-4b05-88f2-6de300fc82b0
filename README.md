# 分题扫描供分接口（FastAPI + SQLite）

分题扫描串卷后，成绩组用本服务核清哪些题分能随图转入正确答卷。服务保存答卷清单、
各卷型题位的评分细则编号、题图归属，支持批量更正题图卷号/题位（允许互换）、
带细则编号的补分，以及可反复拉取的整场分表。

## 一、数据模型（SQLite，文件默认 `/data/grading.db`）

| 表 | 作用 | 关键约束 |
|---|---|---|
| `paper_types` | 卷型清单（A、B…） | 主键 `paper_type` |
| `answer_sheets` | 答卷清单，属于某卷型 | 主键 `sheet_code`，外键到卷型 |
| `slot_rules` | 各卷型每个题位的评分细则编号 | 主键 `(paper_type, slot)`；同号细则可跨卷复用（如两卷 Q1 都是 R1） |
| `images` | 题图归属与分数，分数挂在图上 | 主键 `image_id`；唯一索引 `(sheet_code, slot)` 保证**每卷每题位最多一图、每图只占一处** |
| `meta` | 数据版本号 | 每次已提交的更正/补分/建账 +1，分表随响应返回该版本 |

## 二、核心规则

1. **批量更正整批事务**：先做全部校验（图存在、答卷存在、目标题位在该卷型细则表中存在、
   批内/库内目标位置不冲突），任一不合法整批退回，库内数据与版本号不变。
2. **允许互换**：校验只针对移动后的最终状态，且写入时先摘后挂，互换不撞唯一约束。
3. **分数随图走**：新旧题位细则编号相同 → 分数保留（`score_carried=true`）；
   细则不同 → 分数清空，新题位置为待评（即使日后再移回，分数也不会自动恢复，需重新补分）。
4. **补分强校验细则**：补报必须带 `image_id` + `rule_id` + `score`，
   细则编号与图**当前**题位细则不一致（或图不存在）→ 整批退回，不产生部分写入。
5. **整场分表**：`GET /score-table` 与 `GET /images` 都在**显式只读事务**内先取版号再取数，
   归属、细则、分数与响应版号来自同一份已提交快照；读取期间调图或补分可照常提交，
   本次响应不会混入其后提交（看得到的是取数开始那一刻的整场状态）。
6. **取整场不依赖扫齐、查库恒定**：分表固定两条 SQL（版号 + 一次全量联查），
   查库次数不随答卷数增长；尚未扫描的答卷、无图的空题位都照常列出（`image_id`、
   `score` 为 null，`needs_grading=true`），只有该卷全部题位有图且无待评分才给
   `total_score`，否则为 `null`。
7. 写事务统一 `BEGIN IMMEDIATE` + WAL + busy_timeout：写入串行化，读不阻塞写、写不阻塞读；
   核对/更正期间照常取分、补分，每张分表自带版本号可核对数据是否为同一份。

## 三、启动（Docker Compose）

```bash
docker compose up --build
# 服务 http://localhost:8000 ，Swagger 文档 /docs
# 容器启动时自动建库并写入演示种子（已存在数据则幂等跳过），数据持久化在 volume grading-data
```

本地不用 Docker 时：

```bash
python -m venv .venv && .venv/bin/pip install -r requirements.txt
export GRADING_DB=./data/grading.db
.venv/bin/python -m app.seed                       # 可选：写演示数据
.venv/bin/python -m uvicorn app.main:app --port 8000
```

## 四、可直接操作的 API 请求

### 建账（仅空表可初始化，重复调用返回 409）

```bash
curl -X POST localhost:8000/admin/paper-types -H 'Content-Type: application/json' -d '[
  {"paper_type":"A","name":"A卷"},{"paper_type":"B","name":"B卷"}]'

curl -X POST localhost:8000/admin/answer-sheets -H 'Content-Type: application/json' -d '[
  {"sheet_code":"S-A01","paper_type":"A"},{"sheet_code":"S-B01","paper_type":"B"}]'

curl -X POST localhost:8000/admin/slot-rules -H 'Content-Type: application/json' -d '[
  {"paper_type":"A","slot":"Q1","rule_id":"R1"},
  {"paper_type":"A","slot":"Q2","rule_id":"R2"},
  {"paper_type":"A","slot":"Q3","rule_id":"R3"},
  {"paper_type":"B","slot":"Q1","rule_id":"R1"},
  {"paper_type":"B","slot":"Q2","rule_id":"R2"},
  {"paper_type":"B","slot":"Q3","rule_id":"R4"}]'

curl -X POST localhost:8000/admin/images -H 'Content-Type: application/json' -d '[
  {"image_id":"IMG-001","sheet_code":"S-B01","slot":"Q1","rule_id":"R1","score":5},
  {"image_id":"IMG-002","sheet_code":"S-A01","slot":"Q1","rule_id":"R1","score":3},
  {"image_id":"IMG-003","sheet_code":"S-B01","slot":"Q2","rule_id":"R2","score":8},
  {"image_id":"IMG-004","sheet_code":"S-A01","slot":"Q2","rule_id":"R2","score":6},
  {"image_id":"IMG-005","sheet_code":"S-A01","slot":"Q3","rule_id":"R3","score":10},
  {"image_id":"IMG-006","sheet_code":"S-B01","slot":"Q3","rule_id":"R4","score":null}]'
```

### 1. 批量更正（互换归位，同细则分数随图走）

```bash
curl -X POST localhost:8000/corrections -H 'Content-Type: application/json' -d '{
  "moves": [
    {"image_id":"IMG-001","new_paper_type":"A","new_sheet_code":"S-A01","new_slot":"Q1"},
    {"image_id":"IMG-002","new_paper_type":"B","new_sheet_code":"S-B01","new_slot":"Q1"},
    {"image_id":"IMG-003","new_paper_type":"A","new_sheet_code":"S-A01","new_slot":"Q2"},
    {"image_id":"IMG-004","new_paper_type":"B","new_sheet_code":"S-B01","new_slot":"Q2"}
  ]}'
# 每项返回新旧归属、新旧细则、score 与 score_carried；整批成功 version +1
```

### 2. 冲突整批退回（HTTP 409，库内无改动）

```bash
curl -i -X POST localhost:8000/corrections -H 'Content-Type: application/json' -d '{
  "moves": [
    {"image_id":"IMG-001","new_paper_type":"A","new_sheet_code":"S-A01","new_slot":"Q2"}
  ]}'
# 409 {"error":"conflict","message":"更正存在位置冲突，整批退回","details":[...]}
```

### 3. 细则不同的更正（清分待评）

```bash
curl -X POST localhost:8000/corrections -H 'Content-Type: application/json' -d '{
  "moves": [
    {"image_id":"IMG-005","new_paper_type":"B","new_sheet_code":"S-B01","new_slot":"Q3"},
    {"image_id":"IMG-006","new_paper_type":"A","new_sheet_code":"S-A01","new_slot":"Q3"}
  ]}'
# R3↔R4 细则不同，两图 score 变为 null、score_carried=false
```

### 4. 补分细则不符退回（HTTP 422，整批不写入）

```bash
curl -i -X POST localhost:8000/scores -H 'Content-Type: application/json' -d '{
  "items":[{"image_id":"IMG-006","rule_id":"R4","score":7}]}'
# 422 rule_mismatch：IMG-006 当前题位细则已是 R3
```

### 5. 合规补分（按当前题位细则）

```bash
curl -X POST localhost:8000/scores -H 'Content-Type: application/json' -d '{
  "items":[
    {"image_id":"IMG-006","rule_id":"R3","score":7},
    {"image_id":"IMG-005","rule_id":"R4","score":9}
  ]}'
```

### 6. 反复取整场分表

```bash
curl localhost:8000/score-table
# version + 每卷 rows（slot/rule_id/image_id/score/needs_grading），
# complete=true 时 total_score 为题分之和，否则 null
curl localhost:8000/images          # 图维度明细（每条带同一快照的 version）
curl localhost:8000/health          # 健康检查与当前版本
```

分表与图明细可反复拉取；每次响应的 `version` 就是该份数据对应的已提交版本。
取数期间发生的调图/补分会在下一次请求体现，不会撕裂本次响应。
未扫齐的答卷也在表中（空 `rows` 或全 `needs_grading`），可直接出整场表。

错误响应统一信封：`{"error": "...", "message": "...", "details": [...]}`，
状态码：404 未知图/答卷/题位，409 冲突/重复建账，422 细则不符或请求体校验失败。

## 五、自测

```bash
.venv/bin/python -m pytest tests/ -q     # 18 个用例全部通过
```

覆盖：建账校验与重复初始化拒绝、互换更正随分、跨细则更正清分、批内/库内位置冲突整批回滚、
未知图/未知题位退回、补分细则不符整批退回、移动后旧细则补分被拒、空位/无分阻断总分、
集齐后总分计算、分表可重复取与版本递增、**读取中途提交调图/补分仍返回单一快照**
（无重复图、版号同源）、**分表查库次数与答卷数无关**、**多线程读写压力下无重复图/版号自洽**。

## 六、未完成项 / 边界说明

- 本环境未安装 Docker（无 `docker`/`podman` 命令），`Dockerfile` 与 `docker-compose.yml`
  已做 YAML/语法核对，但未在真实 Docker 守护进程上构建运行；本地以 uvicorn 完成了等价的全流程实测。
- 分表在内存中汇总：5000 份答卷 × 10 题位（5 万行）实测约 0.4 秒、3 次查库。若单场答卷规模
  到达数万份以上，可再加一层按版本的缓存；当前设计优先保证同一快照与查库恒定。
- 建账接口按“仅空表初始化”设计，不提供基础数据的在线修改（题图归属的修改走 `/corrections`）。
- 分数按非负整数处理；如考试允许小数或负分，需调整 `ScoreItem.score` 与库内 CHECK 约束。
- 未做鉴权，默认部署在成绩组内网；如需对外开放应加 API Key/网关认证。
- 题位排序采用自然排序（Q2 在 Q10 前）。
