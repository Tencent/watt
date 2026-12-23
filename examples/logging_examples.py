"""
示例：如何使用增强版日志系统

展示 EnhancedLogManager 的各种功能
"""
import logging
import sys
import time
from pathlib import Path

# 添加项目路径
sys.path.insert(0, str(Path(__file__).parent.parent))

from watt.utils import get_logger, setup_default_logging, LogManager


def example_basic_usage():
    """基础使用示例"""
    print("\n=== 示例 1: 基础使用 ===\n")

    logger = get_logger()

    # 设置控制台输出（彩色）
    logger.setup_console_handler(level=logging.DEBUG, colored=True)

    # 各种级别的日志
    logger.debug("这是一条 DEBUG 消息")
    logger.info("这是一条 INFO 消息")
    logger.success("这是一条 SUCCESS 消息（自定义级别）")
    logger.warning("这是一条 WARNING 消息")
    logger.error("这是一条 ERROR 消息")
    logger.critical("这是一条 CRITICAL 消息")


def example_file_logging():
    """文件日志示例"""
    print("\n=== 示例 2: 文件日志 ===\n")

    logger = get_logger()

    # 设置文件输出（自动轮转）
    log_file = Path.home() / '.watt' / 'logs' / 'example.log'
    logger.setup_file_handler(
        log_file=log_file,
        level=logging.DEBUG,
        max_bytes=1024 * 1024,  # 1MB
        backup_count=3
    )

    logger.info(f"日志将保存到: {log_file}")

    # 写入多条日志
    for i in range(5):
        logger.info(f"测试日志消息 #{i+1}")

    logger.success(f"日志文件创建成功: {logger.get_log_file_path()}")


def example_performance_tracking():
    """性能监控示例"""
    print("\n=== 示例 3: 性能监控 ===\n")

    logger = get_logger()
    logger.setup_console_handler(level=logging.INFO)
    logger.enable_performance_tracking(True)

    # 模拟耗时操作
    logger.start_timer("数据处理")
    time.sleep(0.5)
    logger.info("正在处理数据...")
    time.sleep(0.3)
    logger.end_timer("数据处理")

    # 嵌套计时
    logger.start_timer("整体任务")
    logger.start_timer("子任务1")
    time.sleep(0.2)
    logger.end_timer("子任务1")

    logger.start_timer("子任务2")
    time.sleep(0.15)
    logger.end_timer("子任务2")
    logger.end_timer("整体任务")


def example_exception_logging():
    """异常记录示例"""
    print("\n=== 示例 4: 异常记录 ===\n")

    logger = get_logger()
    logger.setup_console_handler(level=logging.DEBUG)

    try:
        # 故意引发异常
        raise ZeroDivisionError("division by zero")
    except ZeroDivisionError:
        # exception() 方法会自动记录完整的堆栈跟踪
        logger.exception("捕获到除零错误")

    logger.info("程序继续运行...")


def example_formatted_logging():
    """格式化日志示例"""
    print("\n=== 示例 5: 格式化日志 ===\n")

    logger = get_logger()
    logger.setup_console_handler(level=logging.INFO)

    # 使用 % 格式化
    user = "张三"
    action = "登录"
    logger.info("用户 %s 执行了 %s 操作", user, action)

    # 使用 f-string（推荐）
    count = 42
    status = "成功"
    logger.success(f"处理了 {count} 条记录，状态: {status}")

    # 字典格式化
    data = {"tool_id": 1, "duration": 2.5, "status": "completed"}
    logger.info(f"工具执行完成: {data}")


def example_quick_setup():
    """快速设置示例"""
    print("\n=== 示例 6: 快速设置 ===\n")

    # 一行代码完成所有设置
    setup_default_logging(
        console=True,
        file=True,
        qt_widget=None,  # 如果有 Qt 控件，传入这里
        debug_mode=True   # DEBUG 模式
    )

    logger = get_logger()
    logger.debug("DEBUG 模式已启用")
    logger.info("所有输出目标已配置")
    logger.success("日志系统就绪！")


def example_old_interface_compatibility():
    """兼容旧接口示例"""
    print("\n=== 示例 7: 兼容旧接口 ===\n")

    # LogManager 已在文件顶部导入，直接使用即可
    # from watt.utils import LogManager

    # 使用旧的 LogManager 接口
    old_logger = LogManager()
    old_logger.enable_console_output(True)

    old_logger.info("这是使用旧接口的 INFO 消息")
    old_logger.success("这是使用旧接口的 SUCCESS 消息")
    old_logger.warning("这是使用旧接口的 WARNING 消息")
    old_logger.error("这是使用旧接口的 ERROR 消息")

    print("\n✅ 旧接口完全兼容，无需修改现有代码！")


def main():
    """运行所有示例"""
    print("=" * 60)
    print("WATT 增强版日志系统示例")
    print("=" * 60)

    # 运行各个示例
    example_basic_usage()
    example_file_logging()
    example_performance_tracking()
    example_exception_logging()
    example_formatted_logging()
    example_quick_setup()
    example_old_interface_compatibility()

    print("\n" + "=" * 60)
    print("所有示例运行完成！")
    print("=" * 60)

    # 清理旧日志
    logger = get_logger()
    logger.cleanup_old_logs(days=7)


if __name__ == '__main__':
    main()
