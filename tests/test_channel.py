# -*- coding: utf-8 -*-
'''
@ File         : test_channel.py
@ Author       : x
@ Contact      : 
@ Date         : 2026-12-17 15:02:31
@ Description  : 
                 
'''

import sys
import time
import threading

from can import ChannelState, Channel, UpperLayer, BitTimingFd, Message



def test_channel():
    Channel.detect_available_bus_configs()
    Channel.new()

    channel0: Channel = Channel.channels[0]
    filters0 = [{'can_id': 0x123, 'can_mask': 0x7FF}]

    uplayer = UpperLayer('Test')
    uplayer.register_channel(0, filters0)

    channel0.timing = BitTimingFd.from_sample_point(80000000, 500_000, 80, 2000_000, 80)
    channel0.start()
    uplayer.start()

    while True:
        if msg := uplayer.recv(0, 0.01):
            uplayer.send(0, msg, 0.01)
        Channel.detect_available_bus_configs()
        
        time.sleep(0.01)

    # threading.Thread(target=task, daemon=True).start()


        