

def finish_setup(*, agent_terminal=False):
    try:
        start_manager()
    except (KeyboardInterrupt, OSError, RuntimeError, subprocess.SubprocessError):
        print("账号已设置。用户管理器尚未确认就绪，请以 root 重跑 /usr/local/sbin/debian13-agent-init。")
    if not agent_terminal:
        print("请新开 agent 终端，输入 just -g 查看常用命令。", flush=True)
