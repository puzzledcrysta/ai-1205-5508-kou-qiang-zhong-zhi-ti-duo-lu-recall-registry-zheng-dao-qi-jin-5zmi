> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 口腔种植体多路召回与注册证到期禁售联动 (`dental_implant_recall`)

面向口腔医疗器械集采检索与 NMPA 注册证效期合规拦截的纯 Python 3.11 标准库后端服务。系统结合品牌规格词法召回、锥度骨密度几何匹配、诊所历史修复亲和度三路异构通道，联动确定性优先级注册证效期与召回批件门禁、RRF 融合校准、Gamma 截断 IPS 曝光位置纠偏及剔除留痕台账。

## 运行环境

- Python 3.11+（零第三方依赖，纯标准库）
- 默认 HTTP 服务端口：`18508`（容器内 `8000`）

## 常用命令

```bash
# 运行种植体三路召回、注册证吊销升版与缓存失效全流程演示
PYTHONPATH=src python3 -m dental_implant_recall.cli demo

# 运行临期续证裁定、台账缺登硬拦、审计单口径、重启恢复与并发幂等重试演示
PYTHONPATH=src python3 -m dental_implant_recall.cli renewal-demo

# 运行全证过期空池、常量零方差与陈旧乐观锁退化演示
PYTHONPATH=src python3 -m dental_implant_recall.cli degraded

# 启动 HTTP JSON 服务
PYTHONPATH=src python3 -m dental_implant_recall.server --address 127.0.0.1 --port 18508

# 运行单元测试套件
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v
```

## HTTP API 路由

- `GET /healthz`：检查服务与当前 `cert_head_state` 世代指针（含重启后恢复的 `active_cert_epoch`）
- `GET /routes`：导出已注册 HTTP 路由说明
- `POST /dental/v1/recall`：执行三路召回、NMPA 合规门禁剔除（含临期续证采购时刻裁定与台账缺登硬拦）、IPS 纠偏与留痕；响应与审计单携带 `gate_criteria` / `adjudication` 裁定口径
- `POST /dental/v1/certs/publish`：乐观锁发布 NMPA 注册证效期台账世代（支持 `idempotency_key` 与同名同指纹幂等重放）
- `POST /dental/v1/certs/revoke`：紧急吊销或过期特定种植体批件（透传续证事实字段）
- `POST /dental/v1/gate/adjudicate`：按 `purchase_ts`/`surgery_ts` 对指定植体执行临期续证与台账缺登裁定
- `POST /dental/v1/aliases/normalize`：规格尺寸与中英文品牌别名归一
- `POST /dental/v1/eval/metrics`：计算可采种植体列表离线评估指标
- `GET /dental/v1/audit/records`：查询持久化合规剔除审计日志、台账版次与审计单口径
