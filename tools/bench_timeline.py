"""SQLite v2 timeline size sweep using the same isolated reader as the backend comparison."""
if __name__ == '__main__' and not __package__:
    from launch import as_module
    as_module(__file__)
from tools.bench_timeline_backends import main as sweep


def main():
    sweep(sqlite_only=True)


if __name__ == '__main__':
    main()
