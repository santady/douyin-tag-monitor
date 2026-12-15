# 定时触发

## 方案

托管平台自带的 `schedule` 在部分账号上不稳定（到点没有产生运行），因此 `monitor.yml` 里不再配置 `schedule`，
改由外部定时服务按小时调用 `workflow_dispatch`。

| 项 | 值 |
|---|---|
| 频率 | 每小时 |
| 方法 | `POST` |
| URL | `https://api.github.com/repos/<owner>/<repo>/actions/workflows/monitor.yml/dispatches` |
| 请求体 | `{"ref":"main"}` |
| 请求头 | `Accept: application/vnd.github+json`、`Authorization: Bearer <令牌>`、`Content-Type: application/json` |

令牌只需要仓库内容与工作流两项权限，建议设置到期时间并提前更换。

## 检查

1. 定时服务侧看每次执行的状态码与耗时：`204` 为成功。
2. 代码托管侧看是否出现新的 `workflow_dispatch` 运行。
3. `401/403`：令牌失效或权限不足；`404`：仓库名或工作流文件名不对。
4. 托管侧有运行但定时服务报失败：核对请求体与方法。

## 注意

- 定时调用和手动派发可能撞在同一整点；采集脚本有防抖，同一整点内只保留正点那条，跨整点一定追加。
- 不建议在同一小时里重复派发，容易把重试轮挤掉。
- 令牌到期前同时更新定时服务的请求头和前端内置的只读令牌。
- 本机不再保留系统级计划任务，避免和外部定时服务重复触发。