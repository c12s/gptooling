import time


class Stats:
    def __init__(self):
        self.gen = 0.0     
        self.prep = 0.0    
        self.db = 0.0      
        self.nodes = 0
        self.edges = 0


def timed_stream(gen, stats):
    g = iter(gen)
    while True:
        t0 = time.perf_counter()
        try:
            item = next(g)
        except StopIteration:
            stats.gen += time.perf_counter() - t0
            return
        stats.gen += time.perf_counter() - t0
        yield item