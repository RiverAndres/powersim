def calculate_time_deltas(time_index) -> dict:
    """Length in hours of each period of ``time_index``, as ``{t: dt}``; the last period gets
    the length of the previous one."""
    deltas = {}

    for i, t in enumerate(time_index):
        if i < len(time_index) - 1:
            dt = (time_index[i + 1] - t).total_seconds() / 3600
        else:
            dt = (t - time_index[i - 1]).total_seconds() / 3600

        deltas[t] = dt

    return deltas
