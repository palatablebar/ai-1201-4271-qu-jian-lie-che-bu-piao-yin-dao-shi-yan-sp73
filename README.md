> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 区间列车补票引导实验

铁路客服入口运营用它处理区间列车补票会话，输出满足互斥与熔断条件的补票入口。入口参数换版后用真实失败回执触发人工兜底。

## 终端演示

```sh
PYTHONPATH=src python3 -m railentry demo
python3 -m unittest -v
PYTHONPATH=src python3 -m railentry seed
PYTHONPATH=src python3 -m railentry route-ticket sample_data/request.json
PYTHONPATH=src python3 -m railentry status
```

`demo` 在临时库跑完初始发布、增量、降级、回滚和复查。`seed`、`publish`、`route-ticket` 与 `status` 则共享 `--db` 所指的 SQLite 台账，进程重启可继续使用。首次样本发布的预期版本为 0；同一个导入命令可以重复执行。

## 本机 API

```sh
docker compose up -d --build --wait
docker compose exec -T app python3 -m railentry seed
curl -s http://127.0.0.1:18370/healthz
curl -s http://127.0.0.1:18370/routes
curl -s http://127.0.0.1:18370/api/route-ticket \
  -H 'Content-Type: application/json' \
  -H 'Authorization: Bearer railentry-replay-local' \
  --data-binary @sample_data/request.json
docker compose down
```

如需更换本机监听端口，启动 Compose 时设置 `HTTP_PORT`。CLI 可用 `--db` 指定台账位置。

`sample_data/interval_fare_entries.json` 保存可重放的台账变更和查询请求。服务应答包含发布版本、各模块所用配置、结果和降级原因。业务字段见 [接口与数据契约](docs/SPEC.md)，业务规则与单独的回归测试见 [规则和回归索引](docs/DEPTH.md)。
