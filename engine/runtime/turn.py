"""Host entry for one private world transaction, shared by preview and commit."""


def execute(graph, mutation, *, local=False, count_turn=True, recorder=None):
    from meanwhile_native import execute_turn
    return execute_turn(graph, mutation, local=local, count_turn=count_turn, recorder=recorder)
