"""pod 里那份知识库 bare 仓库的服务端：启动整理（bootstrap）与 pre-/post-receive 钩子。"""

#: 本机经它拉推知识库的路径（web/git_http.py 挂在 /git 下，whoami 拼 sync.git_url 也用它）
GIT_URL_PATH = "/git/canon.git"
