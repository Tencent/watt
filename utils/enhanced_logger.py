"""
增强版日志管理器
整合 Python logging 模块，提供更完善的日志功能
"""
import logging
import logging.handlers
import sys
from pathlib import Path
from typing import Optional
from datetime import datetime
from enum import Enum

from watt.core.app_paths import get_log_dir


class LogLevel(Enum):
    """日志级别映射"""
    DEBUG = logging.DEBUG
    INFO = logging.INFO
    WARNING = logging.WARNING
    ERROR = logging.ERROR
    CRITICAL = logging.CRITICAL
    SUCCESS = 25  # 自定义级别，介于 INFO 和 WARNING 之间


# 注册自定义 SUCCESS 级别
logging.addLevelName(LogLevel.SUCCESS.value, "SUCCESS")


class ColoredFormatter(logging.Formatter):
    """带颜色的控制台格式化器"""

    COLORS = {
        'DEBUG': '\033[36m',      # 青色
        'INFO': '\033[37m',       # 白色
        'SUCCESS': '\033[32m',    # 绿色
        'WARNING': '\033[33m',    # 黄色
        'ERROR': '\033[31m',      # 红色
        'CRITICAL': '\033[1;31m',  # 粗体红色
        'RESET': '\033[0m'
    }

    def format(self, record):
        """格式化日志记录（不原地修改 record，避免 ANSI 转义序列污染文件日志）"""
        levelname = record.levelname
        if levelname in self.COLORS:
            orig_level = record.levelname
            orig_msg = record.msg
            try:
                record.levelname = f"{self.COLORS[levelname]}{levelname}{self.COLORS['RESET']}"
                record.msg = f"{self.COLORS[levelname]}{orig_msg}{self.COLORS['RESET']}"
                return super().format(record)
            finally:
                record.levelname = orig_level
                record.msg = orig_msg
        return super().format(record)


class _SafeRotatingFileHandler(logging.handlers.RotatingFileHandler):
    """Windows 多实例并发轮转时忽略 WinError 32 占用冲突，避免写日志崩溃。"""

    def doRollover(self):
        try:
            super().doRollover()
        except PermissionError:
            # Another WATT instance holds an open handle to the same daily log file.
            pass


class EnhancedLogManager:
    """
    增强版日志管理器

    Features:
    - 集成 Python logging 模块
    - 支持多输出目标（控制台、文件）
    - 日志文件轮转（按大小和时间）
    - 自定义日志级别（SUCCESS）
    - 线程安全
    - 性能监控（可选）
    """

    _instance: Optional['EnhancedLogManager'] = None

    def __new__(cls):
        """单例模式"""
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self):
        """初始化日志管理器"""
        if hasattr(self, '_initialized'):
            return

        self._initialized = True
        # Use lowercase 'watt' so that all child loggers obtained via
        # logging.getLogger(__name__) (e.g. 'watt.ui.widgets.cached_shadow')
        # automatically inherit this logger's handlers through Python's
        # hierarchical logger tree ('watt' is the parent of 'watt.*').
        # Previously this was 'WATT' (uppercase), which is a *sibling* of
        # 'watt' in the hierarchy — child module loggers had NO handlers
        # and all their output was silently discarded.
        self.logger = logging.getLogger('watt')
        self.logger.setLevel(logging.DEBUG)
        self.logger.propagate = False  # Prevent propagation to root logger

        # 清除已有的 handler
        self.logger.handlers.clear()

        # 处理器引用
        self._console_handler: Optional[logging.Handler] = None
        self._file_handler: Optional[logging.Handler] = None

        # 默认配置
        self._default_log_dir = get_log_dir()
        self._default_log_dir.mkdir(parents=True, exist_ok=True)

        # 性能监控
        self._performance_tracking = False
        self._start_times = {}

    def setup_console_handler(self, level: int = logging.INFO, colored: bool = True):
        """
        设置控制台输出

        Args:
            level: 日志级别
            colored: 是否使用彩色输出
        """
        # 检查是否有可用的控制台（PyInstaller 打包为 GUI 模式时 sys.stdout 可能为 None）
        if sys.stdout is None:
            return

        if self._console_handler:
            self.logger.removeHandler(self._console_handler)

        self._console_handler = logging.StreamHandler(sys.stdout)
        self._console_handler.setLevel(level)

        if colored and sys.stdout.isatty():
            formatter = ColoredFormatter(
                fmt='[%(asctime)s.%(msecs)03d] [%(levelname)s] %(message)s',
                datefmt='%H:%M:%S'
            )
        else:
            formatter = logging.Formatter(
                fmt='[%(asctime)s.%(msecs)03d] [%(levelname)s] %(message)s',
                datefmt='%H:%M:%S'
            )

        self._console_handler.setFormatter(formatter)
        self.logger.addHandler(self._console_handler)

    def setup_file_handler(
        self,
        log_file: Optional[Path] = None,
        level: int = logging.DEBUG,
        max_bytes: int = 10 * 1024 * 1024,  # 10MB
        backup_count: int = 5,
        encoding: str = 'utf-8'
    ):
        """
        设置文件输出（带轮转）

        Args:
            log_file: 日志文件路径（默认：~/.watt/logs/watt.log）
            level: 日志级别
            max_bytes: 单个日志文件最大大小
            backup_count: 保留的备份文件数量
            encoding: 文件编码
        """
        if self._file_handler:
            self.logger.removeHandler(self._file_handler)
            try:
                self._file_handler.close()
            except (OSError, ValueError, RuntimeError):
                logging.getLogger(__name__).debug("Previous file handler did not close", exc_info=True)

        if log_file is None:
            timestamp = datetime.now().strftime('%Y%m%d')
            log_file = self._default_log_dir / f'watt_{timestamp}.log'

        # 确保日志目录存在
        log_file.parent.mkdir(parents=True, exist_ok=True)

        # 使用安全轮转文件处理器（兼容 Windows 多实例）
        self._file_handler = _SafeRotatingFileHandler(
            filename=str(log_file),
            maxBytes=max_bytes,
            backupCount=backup_count,
            encoding=encoding
        )
        self._file_handler.setLevel(level)

        formatter = logging.Formatter(
            fmt='[%(asctime)s.%(msecs)03d] [%(levelname)s] [%(name)s:%(funcName)s:%(lineno)d] %(message)s',
            datefmt='%Y-%m-%d %H:%M:%S'
        )
        self._file_handler.setFormatter(formatter)
        self.logger.addHandler(self._file_handler)

        self.info(f"日志文件已创建: {log_file}")

    def set_level(self, level: int):
        """设置全局日志级别"""
        self.logger.setLevel(level)

    def set_console_level(self, level: int):
        """Dynamically change the console handler's log level.

        This is the key method that must be called when the user toggles
        debug mode at runtime so that ``log.debug()`` messages from all
        child loggers actually appear on the console.

        Args:
            level: logging.DEBUG, logging.INFO, etc.
        """
        if self._console_handler:
            self._console_handler.setLevel(level)
            self.logger.debug("Console log level changed to %s", logging.getLevelName(level))

    # === 日志记录方法 ===

    def debug(self, message: str, *args, **kwargs):
        """记录 DEBUG 级别日志"""
        self.logger.debug(message, *args, **kwargs)

    def info(self, message: str, *args, **kwargs):
        """记录 INFO 级别日志"""
        self.logger.info(message, *args, **kwargs)

    def success(self, message: str, *args, **kwargs):
        """记录 SUCCESS 级别日志（自定义）"""
        self.logger.log(LogLevel.SUCCESS.value, message, *args, **kwargs)

    def warning(self, message: str, *args, **kwargs):
        """记录 WARNING 级别日志"""
        self.logger.warning(message, *args, **kwargs)

    def error(self, message: str, *args, **kwargs):
        """记录 ERROR 级别日志"""
        self.logger.error(message, *args, **kwargs)

    def critical(self, message: str, *args, **kwargs):
        """记录 CRITICAL 级别日志"""
        self.logger.critical(message, *args, **kwargs)

    def exception(self, message: str, *args, **kwargs):
        """记录异常信息（自动包含堆栈）"""
        self.logger.exception(message, *args, **kwargs)

    def log(self, level: int, message: str, *args, **kwargs):
        """通用日志记录方法"""
        self.logger.log(level, message, *args, **kwargs)

    # === 性能监控 ===

    def enable_performance_tracking(self, enabled: bool = True):
        """启用/禁用性能监控"""
        self._performance_tracking = enabled

    def start_timer(self, operation_name: str):
        """开始计时"""
        if self._performance_tracking:
            import time
            self._start_times[operation_name] = time.perf_counter()
            self.debug(f"⏱️  开始: {operation_name}")

    def end_timer(self, operation_name: str):
        """结束计时并记录"""
        if self._performance_tracking and operation_name in self._start_times:
            import time
            elapsed = time.perf_counter() - self._start_times[operation_name]
            self.info(f"⏱️  完成: {operation_name} (耗时: {elapsed:.3f}s)")
            del self._start_times[operation_name]

    # === 日志管理 ===

    def get_log_file_path(self) -> Optional[Path]:
        """获取当前日志文件路径"""
        if self._file_handler and hasattr(self._file_handler, 'baseFilename'):
            return Path(self._file_handler.baseFilename)
        return None

    def cleanup_old_logs(self, days: int = 7):
        """清理旧日志文件"""
        if not self._default_log_dir.exists():
            return

        import time
        current_time = time.time()
        cutoff_time = current_time - (days * 86400)  # 转换为秒

        removed_count = 0
        for log_file in self._default_log_dir.glob('watt_*.log*'):
            if log_file.stat().st_mtime < cutoff_time:
                try:
                    log_file.unlink()
                    removed_count += 1
                except Exception as e:
                    self.warning(f"无法删除旧日志文件 {log_file}: {e}")

        if removed_count > 0:
            self.info(f"已清理 {removed_count} 个旧日志文件")


# === 全局实例和便捷函数 ===

_log_manager: Optional[EnhancedLogManager] = None


def get_logger() -> EnhancedLogManager:
    """获取全局日志管理器实例"""
    global _log_manager
    if _log_manager is None:
        _log_manager = EnhancedLogManager()
    return _log_manager


def setup_default_logging(
    console: bool = True,
    file: bool = True,
    debug_mode: bool = False
):
    """
    快速设置默认日志配置

    Args:
        console: 启用控制台输出
        file: 启用文件输出
        debug_mode: DEBUG 模式（更详细的日志）
    """
    logger = get_logger()

    level = logging.DEBUG if debug_mode else logging.INFO

    if console:
        logger.setup_console_handler(level=level, colored=True)

    if file:
        logger.setup_file_handler(level=logging.DEBUG)  # 文件总是记录所有级别
        try:
            logger.cleanup_old_logs(days=7)
        except (OSError, ValueError):
            logging.getLogger(__name__).warning("Old log files could not be pruned", exc_info=True)

    logger.info("=" * 50)
    logger.info("WATT 日志系统已启动")
    logger.info(f"日志级别: {'DEBUG' if debug_mode else 'INFO'}")
    if file:
        logger.info(f"日志文件: {logger.get_log_file_path()}")
    logger.info("=" * 50)


# === 兼容旧接口 ===

class LogManager:
    """
    兼容旧接口的包装类
    保持与原有 LogManager 的接口一致
    """
    def __init__(self):
        self._enhanced = get_logger()

    def enable_console_output(self, enabled: bool = True):
        if enabled:
            self._enhanced.setup_console_handler()

    def enable_file_output(self, enabled: bool = True, log_file: str = None):
        if enabled:
            path = Path(log_file) if log_file else None
            self._enhanced.setup_file_handler(path)

    def info(self, message: str):
        self._enhanced.info(message)

    def warning(self, message: str):
        self._enhanced.warning(message)

    def error(self, message: str):
        self._enhanced.error(message)

    def success(self, message: str):
        self._enhanced.success(message)

    def log(self, message: str, level=None):
        self._enhanced.info(message)
