"""Publish FIMI result directories without replacing existing outputs."""

from time import sleep


def publish_directory(source, destination, *, check_cancel=None):
    """Retry short Windows locks after all artifact handles have closed."""
    delays = (0, 0.05, 0.1, 0.2, 0.4)
    for attempt, delay in enumerate(delays):
        if delay:
            sleep(delay)
        if check_cancel is not None:
            check_cancel()
        if destination.exists() or destination.is_symlink():
            raise FileExistsError(destination)
        try:
            source.rename(destination)
            return
        except OSError as error:
            if (
                getattr(error, "winerror", None) not in (5, 32, 33)
                or attempt == len(delays) - 1
                or not source.is_dir()
            ):
                raise
