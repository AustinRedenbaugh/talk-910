import concurrent.futures
import tempfile
import unittest

from voice_channel import VoiceChannel, channel_path, request


class VoiceChannelTests(unittest.TestCase):
    def test_round_trip_and_close(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as directory:
            channel = VoiceChannel(directory)
            try:
                channel.messages.put("What should I work on?")
                response = request(directory, channel.session, "listen")
                self.assertEqual(response, {"status": "message", "text": "What should I work on?"})
                self.assertEqual(request(directory, channel.session, "speak", text="Review the dashboard."),
                                 {"status": "queued"})
                self.assertEqual(channel.replies.get_nowait(), "Review the dashboard.")
                with concurrent.futures.ThreadPoolExecutor() as pool:
                    pending = pool.submit(request, directory, channel.session, "listen")
                    channel.close()
                    self.assertEqual(pending.result(timeout=3), {"status": "closed"})
            finally:
                channel.close()
            self.assertEqual(request(directory, channel.session, "listen"), {"status": "closed"})

    def test_two_sessions_are_isolated(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as directory:
            first = VoiceChannel(directory)
            second = VoiceChannel(directory)
            try:
                request(directory, first.session, "speak", text="First")
                request(directory, second.session, "speak", text="Second")
                self.assertEqual(first.replies.get_nowait(), "First")
                self.assertEqual(second.replies.get_nowait(), "Second")
                with self.assertRaises(ValueError):
                    channel_path(directory, "../other")
            finally:
                first.close()
                second.close()
