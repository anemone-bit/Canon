#!/bin/sh
# 容器入口：先把 /data 理顺（远端仓库、钩子、知识库、索引），再起服务。
# bootstrap 失败（配置错、/data 里有不认识的东西）就退出，原因在容器日志里。
set -e
canon bootstrap
exec canon serve --host 0.0.0.0 --port 8080
