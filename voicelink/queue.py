"""MIT License

Copyright (c) 2023 - present Vocard Development

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""

import discord

from itertools import cycle
from typing import NamedTuple, Optional, Tuple, Callable, Dict, List

from .exceptions import DuplicateTrack, QueueFull, OutofList, VoicelinkException
from .objects import Track
from .enums import LoopType

class HijackPlan(NamedTuple):
    """Tracks staged at the front of the queue by :meth:`Queue.stage_hijack`."""

    track: Track
    accepted: List[Track]
    resume: Optional[Track]
    disabled_track_loop: bool

class LoopTypeCycle:
    def __init__(self) -> None:
        self._cycle = cycle(LoopType)
        self.current = next(self._cycle)

    def next(self) -> LoopType:
        self.current = next(self._cycle)
        return self.current

    def peek_next(self) -> LoopType:
        temp_cycle = cycle(LoopType)
        while next(temp_cycle) != self.current:
            pass
        
        return next(temp_cycle)
    
    def set_mode(self, value: LoopType) -> LoopType:
        while next(self._cycle) != value:
            pass
        self.current = value
        return value

    @property
    def mode(self) -> LoopType:
        return self.current
    
    def __str__(self) -> str:
        return self.current.name.capitalize()

class Queue:
    def __init__(self, size: int, allow_duplicate: bool, get_msg: Callable[[str], str]) -> None:
        self._queue: List[Track] = []
        self._position: int = 0
        self._size: int = size
        self._repeat: LoopTypeCycle = LoopTypeCycle()
        self._repeat_position: int = 0
        self._allow_duplicate: bool = allow_duplicate

        self.get_msg = get_msg

    def get(self) -> Optional[Track]:
        track = None
        try:
            track = self._queue[self._position - 1 if self._repeat.mode == LoopType.TRACK else self._position]
            if self._repeat.mode != LoopType.TRACK:
                self._position += 1
        except:
            if self._repeat.mode == LoopType.QUEUE:
                try:
                    track = self._queue[self._repeat_position]
                    self._position = self._repeat_position + 1
                except IndexError:
                    self._repeat.set_mode(LoopType.OFF)

        return track

    def put(self, item: Track) -> int:
        if self.count >= self._size:
            raise QueueFull(self.get_msg("queue.errors.queueFull").format(self._size))

        self._queue.append(item)
        return self.count

    def put_at_front(self, item: Track) -> int:
        if self.count >= self._size:
            raise QueueFull(self.get_msg("queue.errors.queueFull").format(self._size))

        self._queue.insert(self._position, item)
        return 1

    def discard_upcoming(self, item: Track) -> bool:
        """Remove the first upcoming occurrence of this exact object.

        Identity is used rather than :meth:`Track.__eq__`, which compares
        encoded ids. A resume copy shares its id with the history entry of
        the song it interrupted, and removing by equality would delete that
        history entry instead.
        """
        for index in range(self._position, len(self._queue)):
            if self._queue[index] is item:
                del self._queue[index]
                return True
        return False

    def _accept_hijack_tracks(self, tracks: List[Track], *, current: Optional[Track], skip_duplicates: bool) -> List[Track]:
        """Apply the same duplicate rules as :meth:`Player.add_track`."""
        if self._allow_duplicate:
            accepted = list(tracks)
        else:
            seen = [track.uri for track in self._queue]
            if current is not None:
                seen.append(current.uri)

            accepted = []
            for track in tracks:
                if track.uri in seen:
                    if skip_duplicates:
                        continue
                    raise DuplicateTrack(self.get_msg("queue.errors.duplicateTrack"))
                accepted.append(track)
                seen.append(track.uri)

        if not accepted:
            raise DuplicateTrack(self.get_msg("queue.errors.duplicateTrack"))
        return accepted

    def stage_hijack(
        self,
        current: Optional[Track],
        position_ms: float,
        tracks: List[Track],
        *,
        skip_duplicates: bool = False,
    ) -> HijackPlan:
        """Insert ``tracks`` so they play now, then resume ``current``.

        The interrupted track is copied and placed immediately after the new
        tracks, starting at ``position_ms``. Live and non-seekable tracks
        restart. The rest of the queue is left in place. Track repeat is
        turned off so the next :meth:`get` yields the hijack instead of the
        song that was playing.

        ``skip_duplicates`` matches playlist loading: duplicate entries are
        dropped. A single track still raises :class:`DuplicateTrack`.
        The resume copy is always queued, even when duplicate prevention is on,
        because that song is already in history.

        Raises :class:`QueueFull` or :class:`DuplicateTrack` before the queue
        changes when the request cannot be staged.
        """
        if not tracks:
            raise DuplicateTrack(self.get_msg("queue.errors.duplicateTrack"))

        resume: Optional[Track] = None
        if current is not None:
            stamp = current.resume_at(position_ms)
            if stamp is not None:
                resume = current.copy()
                resume.position = stamp

        accepted = self._accept_hijack_tracks(tracks, current=current, skip_duplicates=skip_duplicates)
        needed = len(accepted) + (1 if resume is not None else 0)
        if self.count + needed > self._size:
            raise QueueFull(self.get_msg("queue.errors.queueFull").format(self._size))

        disabled_track_loop = self._repeat.mode == LoopType.TRACK
        if disabled_track_loop:
            self._repeat.set_mode(LoopType.OFF)

        inserted: List[Track] = []
        position_before = self._position
        try:
            # Resume goes in first so the reversed hijack tracks end up in front of it.
            if resume is not None:
                self.put_at_front(resume)
                inserted.append(resume)
            for track in reversed(accepted):
                self.put_at_front(track)
                inserted.append(track)

            nxt = self.get()
            if nxt is not accepted[0]:
                raise VoicelinkException(self.get_msg("player.errors.noTrackPlaying"))
        except Exception:
            if self._position != position_before:
                self._position = position_before
            for item in inserted:
                self.discard_upcoming(item)
            if disabled_track_loop:
                self._repeat.set_mode(LoopType.TRACK)
            raise

        return HijackPlan(accepted[0], accepted, resume, disabled_track_loop)

    def rollback_hijack(
        self,
        accepted: List[Track],
        resume: Optional[Track],
        *,
        restore_track_loop: bool = False,
    ) -> None:
        """Undo a :meth:`stage_hijack` whose playback never started."""
        if self._position > 0:
            self._position -= 1

        for item in [*accepted, *([resume] if resume is not None else [])]:
            self.discard_upcoming(item)

        if restore_track_loop:
            self._repeat.set_mode(LoopType.TRACK)

    def put_at_index(self, index: int, item: Track) -> None:
        if self.count >= self._size:
            raise QueueFull(self.get_msg("queue.errors.queueFull").format(self._size))

        return self._queue.insert(self._position - 1 + index, item)

    def skipto(self, index: int) -> None:
        if not 0 < index <= self.count:
            raise OutofList(self.get_msg("queue.errors.outOfList"))
        else:
            self._position += index - 1

    def backto(self, index: int) -> None:
        if not self._position - index >= 0:
            raise OutofList(self.get_msg("queue.errors.outOfList"))
        else:
            self._position -= index

    def history_clear(self, is_playing: bool) -> None:
        self._queue[:self._position - 1 if is_playing else self._position] = []
        self._position = 1 if is_playing else 0

    def clear(self) -> None:
        del self._queue[self._position:]

    def replace(self, queue_type: str, replacement: list) -> None:
        if queue_type == "queue":
            self.clear()
            self._queue += replacement
        elif queue_type == "history":
            self._queue[:self._position] = replacement

    def swap(self, track_index1: int, track_index2: int) -> Tuple[Track, Track]:
        try:
            adjusted_position = self._position - 1
            self._queue[adjusted_position + track_index1], self._queue[adjusted_position + track_index2] = self._queue[adjusted_position + track_index2], self._queue[adjusted_position + track_index1]
            return self._queue[adjusted_position + track_index1], self._queue[adjusted_position + track_index2]
        except IndexError:
            raise OutofList(self.get_msg("queue.errors.outOfList"))

    def move(self, target: int, to: int) -> Optional[Track]:
        if not 0 < target <= self.count or not 0 < to:
            raise OutofList(self.get_msg("queue.errors.outOfList"))

        try:
            item = self._queue[self._position + target - 1]
            self._queue.remove(item)
            self.put_at_index(to, item)
            return item
        except:
            raise OutofList(self.get_msg("queue.errors.outOfList"))

    def remove(self, index: int, index2: int = None, member: discord.Member = None) -> Dict[int, Track]:
        pos = self._position - 1

        if index2 is None:
            index2 = index

        elif index2 < index:
            index, index2 = index2, index

        try:
            removed_tracks: Dict[str, Track] = {}
            for i, track in enumerate(self._queue[pos + index: pos + index2 + 1]):
                if member and track.requester != member:
                    continue
            
                self._queue.remove(track)
                removed_tracks[pos + index + i] = track

            return removed_tracks
        except:
            raise OutofList(self.get_msg("queue.errors.outOfList"))

    def history(self, incTrack: bool = False) -> List[Track]:
        if incTrack:
            return self._queue[:self._position]
        return self._queue[:self._position - 1]

    def tracks(self, incTrack: bool = False) -> List[Track]:
        if incTrack:
            return self._queue[self._position - 1:]
        return self._queue[self._position:]

    @property
    def count(self) -> int:
        return len(self._queue[self._position:])
    
    @property
    def repeat(self) -> str:
        return self._repeat.mode.name.capitalize()

    @property
    def is_empty(self) -> bool:
        try:
            self._queue[self._position]
        except:
            return True
        return False

class FairQueue(Queue):
    def __init__(self, size: int, allow_duplicate: bool, get_msg) -> None:
        super().__init__(size, allow_duplicate, get_msg)
        self._set = set()

    def put(self, item: Track) -> int:
        if len(self._queue) >= self._size:
            raise QueueFull(self.get_msg("queue.errors.queueFull").format(self._size))

        tracks = self.tracks(incTrack=True)
        lastIndex = len(tracks)
        for track in reversed(tracks):
            if track.requester == item.requester:
                break
            lastIndex -= 1
        self._set.clear()
        for track in tracks[lastIndex:]:
            if track.requester in self._set:
                break
            lastIndex += 1
            self._set.add(track.requester)

        self.put_at_index(lastIndex, item)
        return lastIndex
    
QUEUE_TYPES: Dict[str, Queue] = {
    "queue": Queue,
    "fairqueue": FairQueue
}
