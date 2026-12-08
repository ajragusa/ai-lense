import threading


class PassGate:
    def __init__(self, max_waiting=8):
        self._max_waiting = max_waiting
        self._mu = threading.Lock()
        self._cv = threading.Condition(self._mu)
        self._busy = False
        self._waiting = 0

    def enter(self):
        with self._mu:
            if self._busy and self._waiting >= self._max_waiting:
                return False
            if self._busy:
                self._waiting += 1
                try:
                    while self._busy:
                        self._cv.wait()
                except BaseException:
                    self._waiting -= 1
                    raise
                self._waiting -= 1
            self._busy = True
            return True

    def leave(self):
        with self._mu:
            self._busy = False
            self._cv.notify()
