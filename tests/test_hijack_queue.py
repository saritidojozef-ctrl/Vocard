"""Queue behaviour for /hijack.

These tests exercise Queue.stage_hijack without Discord or Lavalink.
Player.hijack uses that method, then starts the returned track.
"""

import unittest
from types import SimpleNamespace

from voicelink import Config
from voicelink.enums import LoopType, SearchType
from voicelink.exceptions import DuplicateTrack, QueueFull
from voicelink.objects import Track
from voicelink.player import track_end_should_clear_current
from voicelink.queue import FairQueue, Queue


def _messages(key: str) -> str:
    return {
        "queue.errors.queueFull": "full {0}",
        "queue.errors.duplicateTrack": "duplicate",
        "player.errors.noTrackPlaying": "nothing",
    }.get(key, key)


def make_track(
    title: str,
    *,
    uri: str = None,
    length: int = 180_000,
    stream: bool = False,
    seekable: bool = True,
    end_time: int = None,
    requester_id: int = 1,
) -> Track:
    info = {
        "identifier": title,
        "title": title,
        "author": "artist",
        "uri": uri or f"https://example.com/{title}",
        "sourceName": "youtube",
        "length": length,
        "isStream": stream,
        "isSeekable": seekable,
        "position": 0,
    }
    requester = SimpleNamespace(id=requester_id, bot=False)
    track = Track(
        track_id=f"id:{title}:{requester_id}",
        info=info,
        requester=requester,
        search_type=SearchType.YOUTUBE,
    )
    track.end_time = end_time
    return track


def drain(queue: Queue, first: Track) -> list:
    order = [first]
    for _ in range(20):
        nxt = queue.get()
        if nxt is None:
            break
        order.append(nxt)
    else:
        raise AssertionError("playback did not finish")
    return order


class HijackQueueTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Config({
            "token": "test",
            "client_id": 1,
            "genius_token": "test",
            "mongodb_url": "mongodb://localhost",
            "mongodb_name": "test",
            "default_search_platform": "youtube",
            "sources_settings": {},
        })

    def queue(self, *, size: int = 100, duplicates: bool = True, fair: bool = False) -> Queue:
        kind = FairQueue if fair else Queue
        return kind(size, duplicates, _messages)

    def playing(self, *upcoming: Track, current: Track = None, fair: bool = False, duplicates: bool = True, size: int = 100):
        """A player that has already started ``current``, with ``upcoming`` still queued."""
        queue = self.queue(size=size, duplicates=duplicates, fair=fair)
        current = current or make_track("original")
        queue.put(current)
        for track in upcoming:
            queue.put(track)
        self.assertIs(queue.get(), current)
        return queue, current

    def test_resume_copy_keeps_history_track_intact(self):
        original = make_track("original", end_time=90_000)
        clone = original.copy()
        clone.position = 45_000
        clone.end_time = 80_000

        self.assertEqual(original.position, 0)
        self.assertEqual(original.end_time, 90_000)
        self.assertEqual(clone.position, 45_000)
        self.assertEqual(clone.end_time, 80_000)
        self.assertEqual(clone.track_id, original.track_id)
        self.assertIsNot(clone, original)
        # Equality is by encoded id, which is why queue removal cannot use list.remove.
        self.assertEqual(clone, original)

    def test_resume_timestamp_rules(self):
        song = make_track("song", length=180_000, end_time=90_000)
        self.assertEqual(song.resume_at(45_000), 45_000)
        self.assertIsNone(song.resume_at(90_000))
        self.assertIsNone(song.resume_at(120_000))

        stream = make_track("live", stream=True, length=0, seekable=False)
        self.assertEqual(stream.resume_at(50_000), 0)

        fixed = make_track("file", seekable=False)
        self.assertEqual(fixed.resume_at(50_000), 0)

        open_ended = make_track("full")
        self.assertEqual(open_ended.resume_at(1), 1)
        self.assertIsNone(open_ended.resume_at(180_000))

    def test_hijack_resumes_at_cutoff_and_leaves_the_rest(self):
        later = make_track("later")
        queue, original = self.playing(later)
        hijack = make_track("hijack")

        plan = queue.stage_hijack(original, 45_000, [hijack])
        order = drain(queue, plan.track)

        self.assertEqual([track.title for track in order], ["hijack", "original", "later"])
        self.assertIs(order[0], hijack)
        self.assertEqual(order[1].position, 45_000)
        self.assertIsNot(order[1], original)
        self.assertEqual(original.position, 0)
        self.assertIs(order[2], later)
        self.assertIs(queue.history()[0], original)

    def test_stacked_hijacks_resume_in_reverse_order(self):
        later = make_track("later")
        queue, original = self.playing(later)
        first = make_track("A")
        second = make_track("B")

        first_plan = queue.stage_hijack(original, 45_000, [first])
        second_plan = queue.stage_hijack(first_plan.track, 10_000, [second])
        order = drain(queue, second_plan.track)

        self.assertEqual([track.title for track in order], ["B", "A", "original", "later"])
        self.assertEqual(order[1].position, 10_000)
        self.assertEqual(order[2].position, 45_000)
        self.assertIsNot(order[1], first)
        self.assertIs(order[3], later)

    def test_playlist_plays_in_order_before_the_interrupted_song(self):
        later = make_track("later")
        queue, original = self.playing(later)
        playlist = [make_track("P1"), make_track("P2"), make_track("P3")]

        plan = queue.stage_hijack(original, 12_000, playlist, skip_duplicates=True)
        order = drain(queue, plan.track)

        self.assertEqual([track.title for track in order], ["P1", "P2", "P3", "original", "later"])
        self.assertEqual(order[3].position, 12_000)
        self.assertIs(order[4], later)

    def test_nothing_playing_starts_the_request_and_keeps_the_queue(self):
        queue = self.queue()
        waiting = make_track("waiting")
        queue.put(waiting)
        requested = make_track("now")

        plan = queue.stage_hijack(None, 0, [requested])
        order = drain(queue, plan.track)

        self.assertIsNone(plan.resume)
        self.assertEqual([track.title for track in order], ["now", "waiting"])
        self.assertIs(order[1], waiting)

    def test_nothing_playing_and_empty_queue_just_starts(self):
        queue = self.queue()
        requested = make_track("now")

        plan = queue.stage_hijack(None, 0, [requested])

        self.assertIs(plan.track, requested)
        self.assertIsNone(plan.resume)
        self.assertIsNone(queue.get())

    def test_finished_track_is_not_requeued(self):
        later = make_track("later")
        original = make_track("original", length=30_000)
        queue, original = self.playing(later, current=original)
        requested = make_track("now")

        plan = queue.stage_hijack(original, 30_000, [requested])
        order = drain(queue, plan.track)

        self.assertIsNone(plan.resume)
        self.assertEqual([track.title for track in order], ["now", "later"])

    def test_live_stream_restarts(self):
        live = make_track("radio", stream=True, length=0, seekable=False)
        queue, live = self.playing(current=live)
        requested = make_track("now")

        plan = queue.stage_hijack(live, 999_999, [requested])

        self.assertEqual(plan.resume.position, 0)
        self.assertEqual(plan.resume.title, "radio")

    def test_duplicate_request_is_rejected_but_resume_copy_is_allowed(self):
        later = make_track("later")
        queue, original = self.playing(later, duplicates=False)
        same = make_track("again", uri=original.uri)

        with self.assertRaises(DuplicateTrack):
            queue.stage_hijack(original, 5_000, [same])
        self.assertEqual([track.title for track in queue._queue], ["original", "later"])
        self.assertEqual(queue._position, 1)

        other = make_track("other")
        plan = queue.stage_hijack(original, 5_000, [other])
        self.assertEqual(plan.resume.uri, original.uri)
        self.assertEqual(plan.resume.position, 5_000)

    def test_playlist_skips_duplicates_and_keeps_order(self):
        queued = make_track("P2")
        queue, original = self.playing(queued, duplicates=False)
        playlist = [make_track("P1"), make_track("P2-dup", uri=queued.uri), make_track("P3")]

        plan = queue.stage_hijack(original, 1_000, playlist, skip_duplicates=True)
        order = drain(queue, plan.track)

        self.assertEqual([track.title for track in order], ["P1", "P3", "original", "P2"])

    def test_playlist_of_only_duplicates_does_not_touch_the_queue(self):
        queue, original = self.playing(duplicates=False)
        before = list(queue._queue)
        duplicate = make_track("dup", uri=original.uri)

        with self.assertRaises(DuplicateTrack):
            queue.stage_hijack(original, 1_000, [duplicate, make_track("dup2", uri=original.uri)], skip_duplicates=True)

        self.assertEqual(queue._queue, before)
        self.assertEqual(queue._position, 1)

    def test_queue_full_does_not_leave_a_partial_insert(self):
        later = make_track("later")
        queue, original = self.playing(later, size=2)
        before = (list(queue._queue), queue._position)

        with self.assertRaises(QueueFull):
            queue.stage_hijack(original, 1_000, [make_track("A"), make_track("B")], skip_duplicates=True)

        self.assertEqual(queue._queue, before[0])
        self.assertEqual(queue._position, before[1])

    def test_failed_insert_rolls_back_and_restores_track_repeat(self):
        later = make_track("later")
        queue, original = self.playing(later)
        queue._repeat.set_mode(LoopType.TRACK)
        calls = {"n": 0}
        original_put = queue.put_at_front

        def fail_second(item):
            calls["n"] += 1
            if calls["n"] == 2:
                raise QueueFull("boom")
            return original_put(item)

        queue.put_at_front = fail_second
        before = list(queue._queue)

        with self.assertRaises(QueueFull):
            queue.stage_hijack(original, 4_000, [make_track("A")])

        self.assertEqual(queue._queue, before)
        self.assertEqual(queue._position, 1)
        self.assertEqual(queue._repeat.mode, LoopType.TRACK)

    def test_track_repeat_is_disabled_so_the_hijack_plays(self):
        later = make_track("later")
        queue, original = self.playing(later)
        queue._repeat.set_mode(LoopType.TRACK)
        requested = make_track("now")

        plan = queue.stage_hijack(original, 8_000, [requested])

        self.assertTrue(plan.disabled_track_loop)
        self.assertEqual(queue._repeat.mode, LoopType.OFF)
        self.assertIs(plan.track, requested)

    def test_rollback_restores_the_queue_after_a_staged_hijack(self):
        later = make_track("later")
        queue, original = self.playing(later)
        queue._repeat.set_mode(LoopType.TRACK)
        before = list(queue._queue)
        requested = make_track("now")

        plan = queue.stage_hijack(original, 8_000, [requested])
        queue.rollback_hijack(plan.accepted, plan.resume, restore_track_loop=True)

        self.assertEqual(queue._queue, before)
        self.assertEqual(queue._position, 1)
        self.assertEqual(queue._repeat.mode, LoopType.TRACK)
        self.assertEqual(original.position, 0)

    def test_fair_queue_still_puts_the_hijack_first(self):
        queue = self.queue(fair=True)
        original = make_track("original", requester_id=1)
        first = make_track("first", requester_id=2)
        second = make_track("second", requester_id=3)
        queue._queue = [original, first, second]
        queue._position = 1
        requested = make_track("now", requester_id=2)

        plan = queue.stage_hijack(original, 2_000, [requested])
        order = drain(queue, plan.track)

        self.assertEqual([track.title for track in order], ["now", "original", "first", "second"])

    def test_discard_upcoming_does_not_remove_the_history_entry(self):
        queue, original = self.playing()
        plan = queue.stage_hijack(original, 3_000, [make_track("now")])

        self.assertFalse(queue.discard_upcoming(original))
        self.assertIs(queue._queue[0], original)
        self.assertTrue(queue.discard_upcoming(plan.resume))
        self.assertTrue(all(item is not plan.resume for item in queue._queue))
        self.assertIs(queue._queue[0], original)

    def test_track_end_keeps_a_hijack_that_already_claimed_playback(self):
        current = make_track("now")
        self.assertFalse(track_end_should_clear_current(current, "id:original:1", suppressed=True))
        # Same encoded id as the song that was interrupted, which happens when
        # the hijack is the same track and duplicate tracks are allowed.
        self.assertFalse(track_end_should_clear_current(current, current.track_id, suppressed=True))
        self.assertTrue(track_end_should_clear_current(current, current.track_id, suppressed=False))
        self.assertFalse(track_end_should_clear_current(current, "id:other:1", suppressed=False))
        self.assertTrue(track_end_should_clear_current(None, "id:other:1", suppressed=False))


if __name__ == "__main__":
    unittest.main()
