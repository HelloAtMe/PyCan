# -*- coding: utf-8 -*-
'''
@ File         : channel.py
@ Author       : x
@ Contact      :
@ Date         : 2026-12-17 11:25:49
@ Description  : Channel / UpperLayer 层，负责总线生命周期管理与报文分发。
'''

import logging

from dataclasses import dataclass, field
from threading import Semaphore, Event, Thread, Lock, RLock, current_thread
from typing import Optional, Union, List, Tuple, Dict
from queue import Queue, Empty, Full
from enum import Enum, auto

from ..message import Message
from ..bus import BusABC
from ..interface import Bus, detect_available_configs
from ..typechecking import CanFilters
from ..bit_timing import BitTiming, BitTimingFd


logger = logging.getLogger(__name__)


class ChannelState(Enum):
    IDLE = auto()
    STARTING = auto()
    STARTED = auto()
    STOPPING = auto()
    STOPPED = auto()


@dataclass()
class BusConfig:
    channel: Optional["Channel"] = field(default=None, compare=False)
    content: dict = field(default_factory=dict, compare=False)

    @property
    def name(self) -> str:
        interface = self.content.get("interface")
        channel = self.content.get("channel")
        if interface is None or channel is None:
            return ""
        return f"{interface} {channel}"


class Channel:
    VALID_INTERFACES = ("pcan", "vector", "bmcan", "tosun", "zlgcan")
    MAX_CHANNELS = 4
    # recv 阻塞超时：既让驱动/系统调用等待数据而不是空转轮询，
    # 又保证 stop() 能在有限时间内退出接收线程。
    RECV_TIMEOUT = 0.05

    available_bus_configs: List[BusConfig] = []
    channels: List[Optional["Channel"]] = [None] * MAX_CHANNELS
    _class_lock = RLock()

    def __init__(self, index: int):
        if not 0 <= index < self.MAX_CHANNELS:
            raise IndexError(f"Channel index {index} is out of range [0, {self.MAX_CHANNELS - 1}].")

        self.index: int = index
        self.bus_config: Optional[BusConfig] = None

        self._timing: Optional[Union[BitTiming, BitTimingFd]] = None

        self._state: ChannelState = ChannelState.IDLE
        self._state_lock = Lock()

        self._uplayers: List["UpperLayer"] = []
        self._uplayers_lock = Lock()

        self._bus: Optional[BusABC] = None
        self._bus_semaphore: Semaphore = Semaphore()

        self._recv_thread: Optional[Thread] = None
        self._stop_event = Event()

    @property
    def uplayers(self) -> Tuple["UpperLayer", ...]:
        with self._uplayers_lock:
            return tuple(self._uplayers)

    @property
    def state(self) -> ChannelState:
        return self._state

    @property
    def timing(self) -> Optional[Union[BitTiming, BitTimingFd]]:
        return self._timing

    @timing.setter
    def timing(self, value: Optional[Union[BitTiming, BitTimingFd]]):
        self._timing = value

    @classmethod
    def _release_channel(cls, channel: "Channel"):
        """Stop a channel and detach it from the class registry and its bus config.

        Caller must hold :attr:`_class_lock`.
        """
        channel.stop()
        for uplayer in channel.uplayers:
            uplayer.unregister_channel(channel.index)
        if channel.bus_config is not None:
            channel.bus_config.channel = None
        cls.channels[channel.index] = None

    @classmethod
    def detect_available_bus_configs(cls):
        with cls._class_lock:
            new_config_dict: Dict[str, BusConfig] = {}
            for cfg in detect_available_configs(cls.VALID_INTERFACES):
                conf = BusConfig(channel=None, content=cfg)
                if not conf.name:
                    logger.warning("Ignore bus config without interface/channel: %s", cfg)
                    continue
                new_config_dict[conf.name] = conf

            old_config_dict: Dict[str, BusConfig] = {
                conf.name: conf for conf in cls.available_bus_configs if conf.name
            }

            for key, conf in old_config_dict.items():
                if key not in new_config_dict and conf.channel is not None:
                    channel = conf.channel
                    cls._release_channel(channel)
                    logger.warning(
                        "The device on Channel %d could not be detected, disable channel %d.",
                        channel.index,
                        channel.index,
                    )

            cls.available_bus_configs = [
                old_config_dict.get(key, conf) for key, conf in new_config_dict.items()
            ]

    @classmethod
    def new(
        cls,
        bus_config: Optional[BusConfig] = None,
        channel_index: Optional[int] = None,
    ) -> Optional["Channel"]:
        """Create a channel for the specified bus config.

        :param bus_config:
            The bus config to bind the new channel to. Must be one of
            :attr:`available_bus_configs`. If ``None``, the first available
            (unused) detected bus config is used.
        :param channel_index:
            The channel slot to occupy. If ``None``, the first free slot is
            used. Must be in ``[0, MAX_CHANNELS - 1]``.
        :return:
            The created :class:`Channel`, or ``None`` if the channel could not
            be created.
        """
        if bus_config is not None and (
            not isinstance(bus_config, BusConfig) or not bus_config.name
        ):
            raise ValueError(
                "Invalid bus_config: it must be a BusConfig containing both "
                "'interface' and 'channel'."
            )

        if channel_index is not None and not 0 <= channel_index < cls.MAX_CHANNELS:
            raise IndexError(
                f"Channel index {channel_index} is out of range [0, {cls.MAX_CHANNELS - 1}]."
            )

        with cls._class_lock:
            cls.detect_available_bus_configs()

            if channel_index is not None and cls.channels[channel_index] is not None:
                logger.error(
                    "Unable to create a new channel; channel %d is already occupied by '%s'.",
                    channel_index,
                    cls.channels[channel_index].bus_config.name
                    if cls.channels[channel_index].bus_config is not None
                    else "",
                )
                return None

            if bus_config is None:
                candidates = [conf for conf in cls.available_bus_configs if conf.channel is None]
                if not candidates:
                    logger.error("Unable to create a new channel; no extra devices were found.")
                    return None
                bus_config = candidates[0]
            else:
                # Prefer the instance already tracked by detection so that its
                # channel binding survives subsequent detect_available_bus_configs() calls.
                matched = next(
                    (
                        conf
                        for conf in cls.available_bus_configs
                        if conf is bus_config or conf.name == bus_config.name
                    ),
                    None,
                )
                if matched is None:
                    logger.error(
                        "Unable to create a new channel; bus config '%s' is not in available_bus_configs.",
                        bus_config.name,
                    )
                    return None
                bus_config = matched

                if bus_config.channel is not None:
                    logger.error(
                        "Unable to create a new channel; bus config '%s' is already in use by Channel %d.",
                        bus_config.name,
                        bus_config.channel.index,
                    )
                    return None

            if channel_index is None:
                if cls.channels.count(None) == 0:
                    logger.error("Unable to create a new channel; there are already %d channels.", cls.MAX_CHANNELS)
                    return None
                channel_index = cls.channels.index(None)

            channel = Channel(channel_index)
            channel.bus_config = bus_config
            bus_config.channel = channel
            cls.channels[channel_index] = channel
            logger.info("Channel %d was successfully created with '%s'.", channel_index, bus_config.name)
            return channel

    @classmethod
    def delete(cls, channel: Union[int, "Channel"]) -> bool:
        """Delete a channel created by :meth:`new`.

        Stops the channel, unregisters all its upper layers, frees the channel
        slot and releases the bound bus config so it can be reused by a later
        :meth:`new` call.

        :param channel:
            The channel index or the :class:`Channel` instance to delete.
        :return:
            ``True`` if the channel was deleted, ``False`` if no such channel
            exists.
        """
        if isinstance(channel, Channel):
            channel_index = channel.index
            target: Optional[Channel] = channel
        elif isinstance(channel, int) and not isinstance(channel, bool):
            channel_index = channel
            target = None
        else:
            raise TypeError("channel must be a channel index (int) or a Channel instance.")

        if not 0 <= channel_index < cls.MAX_CHANNELS:
            raise IndexError(
                f"Channel index {channel_index} is out of range [0, {cls.MAX_CHANNELS - 1}]."
            )

        with cls._class_lock:
            existing = cls.channels[channel_index]
            if existing is None:
                logger.warning("Channel %d does not exist; nothing to delete.", channel_index)
                return False

            if target is not None and existing is not target:
                logger.warning(
                    "Channel %d is not the given Channel instance; nothing to delete.", channel_index
                )
                return False

            cls._release_channel(existing)
            logger.info("Channel %d was successfully deleted.", channel_index)
            return True

    def start(self):
        with self._state_lock:
            if self._state not in (ChannelState.IDLE, ChannelState.STOPPED):
                raise RuntimeError(
                    f"Channel {self.index} is {self._state.name}; the channel can not be started."
                )

            if self._timing is None:
                raise RuntimeError(f"Channel {self.index} has not been set valid baudrate.")

            if self.bus_config is None:
                raise RuntimeError(f"Channel {self.index} has no bus config.")

            if self._recv_thread is not None and self._recv_thread.is_alive():
                raise RuntimeError(f"Channel {self.index} previous receive thread is still running.")

            self.bus_config.content["timing"] = self._timing

            self._bus = Bus(**self.bus_config.content)

            self._stop_event.clear()
            self._state = ChannelState.STARTING
            self._recv_thread = Thread(
                target=self._recv,
                name=f"Channel-{self.index}-rx",
                daemon=True,
            )
            self._recv_thread.start()

    def send(self, msg: Message, timeout: Optional[float] = 0.0) -> bool:
        if self._state not in (ChannelState.STARTING, ChannelState.STARTED):
            logger.warning("Channel %d is %s; message dropped.", self.index, self._state.name)
            return False

        bus = self._bus
        if bus is None:
            logger.warning("Channel %d has no bus; message dropped.", self.index)
            return False

        logger.debug("Channel %d send: %s", self.index, msg)
        with self._bus_semaphore:
            bus.send(msg, timeout)
        return True

    def _recv(self):
        current = current_thread()
        bus = self._bus
        with self._state_lock:
            if self._stop_event.is_set() or bus is None:
                self._state = ChannelState.STOPPED
                return
            self._state = ChannelState.STARTED

        logger.debug("Channel %d started.", self.index)

        try:
            while not self._stop_event.is_set():
                try:
                    msg = bus.recv(timeout=self.RECV_TIMEOUT)
                except Exception:
                    logger.exception("Channel %d receive failed; receive thread exits.", self.index)
                    break

                if msg is None:
                    continue

                logger.debug("Channel %d receive: %s", self.index, msg)
                for ul in self.uplayers:
                    ul.put_rx(self.index, msg)
        finally:
            with self._state_lock:
                if self._recv_thread is current:
                    self._state = ChannelState.STOPPED
            logger.debug("Channel %d receive thread exited.", self.index)

    def add_uplayer(self, uplayer: "UpperLayer"):
        """no need to consider condition of is_start"""
        with self._uplayers_lock:
            if uplayer not in self._uplayers:
                self._uplayers.append(uplayer)

    def remove_uplayer(self, uplayer: "UpperLayer"):
        """no need to consider condition of is_start"""
        with self._uplayers_lock:
            if uplayer in self._uplayers:
                self._uplayers.remove(uplayer)

    def stop(self, timeout: Optional[float] = 1.0):
        with self._state_lock:
            if self._state not in (ChannelState.STARTING, ChannelState.STARTED):
                return
            self._state = ChannelState.STOPPING
            self._stop_event.set()
            thread = self._recv_thread

        if thread is not None and thread is not current_thread():
            thread.join(timeout)
            if thread.is_alive():
                logger.warning(
                    "Channel %d receive thread did not stop within %s s.", self.index, timeout
                )

        with self._bus_semaphore:
            bus, self._bus = self._bus, None

        if bus is not None:
            bus.shutdown()

        self._recv_thread = None
        with self._state_lock:
            self._state = ChannelState.STOPPED

        logger.debug("Channel %d stopped.", self.index)


class UpperLayer:
    def __init__(self, name: str, rx_queue_maxsize: int = 1000):
        self.name: str = name

        self._is_start: bool = False
        self._filters: List[Optional[CanFilters]] = [None] * Channel.MAX_CHANNELS
        self._rx_queues: List[Optional[Queue]] = [None] * Channel.MAX_CHANNELS
        self._rx_queue_maxsize = rx_queue_maxsize

    def start(self):
        self._is_start = True

    def stop(self):
        self._is_start = False

    @staticmethod
    def _validate_channel_index(channel_index: int):
        if not 0 <= channel_index < Channel.MAX_CHANNELS:
            raise IndexError(
                f"Channel index {channel_index} is out of range [0, {Channel.MAX_CHANNELS - 1}]."
            )

    @classmethod
    def _get_channel(cls, channel_index: int) -> "Channel":
        cls._validate_channel_index(channel_index)
        channel = Channel.channels[channel_index]
        if channel is None:
            raise ValueError(f"Channel {channel_index} is not valid.")
        return channel

    def register_channel(self, channel_index: int, filters: CanFilters):
        channel = self._get_channel(channel_index)

        # 先准备好过滤器和队列，再挂载到 channel 上，
        # 避免接收线程在队列尚未创建时通过 put_rx 投递消息。
        self._filters[channel_index] = filters
        self._rx_queues[channel_index] = Queue(maxsize=self._rx_queue_maxsize)
        channel.add_uplayer(self)

    def unregister_channel(self, channel_index: int):
        self._validate_channel_index(channel_index)

        # channel 可能已经被移除（例如设备掉线），这里不再抛异常。
        channel = Channel.channels[channel_index]
        if channel is not None:
            channel.remove_uplayer(self)

        self._filters[channel_index] = None
        self._rx_queues[channel_index] = None

    def _matches_filters(self, channel_index: int, msg: Message) -> bool:
        """Checks whether the given message matches at least one of the
        current filters. See :meth:`~can.BusABC.set_filters` for details
        on how the filters work.

        This method should not be overridden.

        :param msg:
            the message to check if matching
        :return: whether the given message matches at least one filter
        """
        filters = self._filters[channel_index]
        # if no filters are set, all messages are matched
        if filters is None:
            return True

        for _filter in filters:
            # check if this filter even applies to the message
            if "extended" in _filter:
                if _filter["extended"] != msg.is_extended_id:
                    continue

            # then check for the mask and id
            can_id = _filter["can_id"]
            can_mask = _filter["can_mask"]

            # basically, we compute
            # `msg.arbitration_id & can_mask == can_id & can_mask`
            # by using the shorter, but equivalent from below:
            if (can_id ^ msg.arbitration_id) & can_mask == 0:
                return True

        # nothing matched
        return False

    def send(self, channel_index: int, msg: Message, timeout: Optional[float]) -> bool:
        if not self._is_start:
            return False

        channel = self._get_channel(channel_index)

        logger.debug("UpperLayer %s Channel %d send message: %s.", self.name, channel_index, msg)
        return channel.send(msg, timeout)

    def recv(self, channel_index: int, timeout: Optional[float]) -> Optional[Message]:
        if not self._is_start:
            return None

        self._validate_channel_index(channel_index)

        rx_queue = self._rx_queues[channel_index]
        if rx_queue is None:
            raise ValueError(
                f"UpperLayer {self.name} Channel {channel_index} recv failed, "
                f"must register channel {channel_index} first."
            )

        try:
            msg = rx_queue.get(timeout=timeout)
        except Empty:
            return None

        logger.debug("UpperLayer %s Channel %d receive message: %s.", self.name, channel_index, msg)
        return msg

    def put_rx(self, channel_index: int, msg: Message, timeout: Optional[float] = 0.0):
        if not self._is_start:
            return

        self._validate_channel_index(channel_index)

        rx_queue = self._rx_queues[channel_index]
        if rx_queue is None:
            # channel 可能刚被注销，静默丢弃，避免异常中断整个接收线程。
            return

        if not self._matches_filters(channel_index, msg):
            return

        try:
            rx_queue.put(msg, timeout=timeout)
        except Full:
            logger.warning(
                "UpperLayer %s Channel %d message queue is full; message dropped.",
                self.name,
                channel_index,
            )
