def create_app(**options):
    """Build the v2 host lazily so stdlib fixture clients need no native binding."""
    from .main import create_app as factory
    return factory(**options)