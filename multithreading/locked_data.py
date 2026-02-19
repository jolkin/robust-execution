import threading
import time

class LockedData:
    def __init__(self):
        self.lock = threading.Lock()
        self.number = 0

    def acquire(self):
        self.lock.acquire()

    def release(self):
        self.lock.release()

    def add(self, number, is_slow=False):
        if is_slow:
            time.sleep(2)
        self.lock.acquire()
        self.number += number
        print(f"added to get {self.number}")
        self.lock.release()

    def multiply(self, number):
        self.lock.acquire()
        self.number *= number
        print(f"multiplied {self.number}")
        self.lock.release()