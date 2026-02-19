import threading
import requests
import time

def post_add():
    requests.post("http://127.0.0.1:8000/add")

def post_multi():
    requests.post("http://127.0.0.1:8000/multiply")

def post_slow_add():
    requests.post("http://127.0.0.1:8000/add-slow")

def no_sleep():
    t_add = threading.Thread(target=post_add)
    t_multi = threading.Thread(target=post_multi)
    t_add.start()
    time.sleep(1)
    t_multi.start()

def with_sleep():
    t_add = threading.Thread(target=post_slow_add)
    t_multi = threading.Thread(target=post_multi)
    t_add.start()
    #time.sleep(1)
    t_multi.start()

with_sleep()