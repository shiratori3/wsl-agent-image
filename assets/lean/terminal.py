def setup(*, just_initialized=False):
    code = 0
    if not CONFIGURED.exists() and foreground():
        try:
            code = subprocess.run(["/usr/local/bin/debian13-agent-setup", "--first"],
                                  cwd="/home/agent", check=False).returncode
        except (KeyboardInterrupt, OSError):
            code = 1
        if code:
            print("账号已保留。可运行 just -g setup 继续配置。", file=sys.stderr)
    if just_initialized or grp.getgrnam("sudo").gr_gid not in os.getgroups():
        print("使用 sudo 前请从 Windows 新开 agent 终端。输入 just -g 查看常用命令。")
    return code
