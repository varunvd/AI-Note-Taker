"""
Logging utility for AI Meeting Notetaker
"""
import os
import logging
from logging.handlers import RotatingFileHandler
from datetime import datetime

def setup_logger(name: str = 'ai_meeting_notetaker') -> logging.Logger:
    """Setup application logger"""

    # Create logger
    logger = logging.getLogger(name)
    logger.setLevel(getattr(logging, os.getenv('LOG_LEVEL', 'INFO')))

    # Avoid duplicate handlers
    if logger.handlers:
        return logger

    # Create formatter
    formatter = logging.Formatter(
        '%(asctime)s - %(name)s - %(levelname)s - %(filename)s:%(lineno)d - %(message)s'
    )

    # Console handler
    console_handler = logging.StreamHandler()
    console_handler.setLevel(logging.INFO)
    console_handler.setFormatter(formatter)
    logger.addHandler(console_handler)

    # File handler (if log file specified)
    log_file = os.getenv('LOG_FILE')
    if log_file:
        # Create logs directory if it doesn't exist
        log_dir = os.path.dirname(log_file)
        if log_dir:
            os.makedirs(log_dir, exist_ok=True)

        file_handler = RotatingFileHandler(
            log_file,
            maxBytes=10*1024*1024,  # 10MB
            backupCount=5
        )
        file_handler.setLevel(logging.DEBUG)
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)

    return logger
