import unittest
from unittest import mock

from winbridge import audio, audiolink

SCARLETT_OUT = "alsa_output.usb-Focusrite_Scarlett_Solo_USB_A1B2C3D4E5F6G7-00.Direct__Direct__sink"
SCARLETT_IN = "alsa_input.usb-Focusrite_Scarlett_Solo_USB_A1B2C3D4E5F6G7-00.Direct__Direct__source"
LAPTOP_IN = "alsa_input.pci-0000_00_1f.3.analog-stereo"
LAPTOP_OUT = "alsa_output.pci-0000_00_1f.3.analog-stereo"

LINKS = f"""  64 {SCARLETT_OUT}:playback_FL
  94   |<-   92 WEBRTC VoiceEngine:output_FL
  68 {SCARLETT_IN}:capture_FL
 101   |->   97 WEBRTC VoiceEngine:input_FL
  92 WEBRTC VoiceEngine:output_FL
  94   |->   64 {SCARLETT_OUT}:playback_FL
"""

OUTS = {
    68: f"{SCARLETT_IN}:capture_FL", 69: f"{SCARLETT_IN}:capture_FR",
    70: f"{LAPTOP_IN}:capture_FL", 71: f"{LAPTOP_IN}:capture_FR",
    200: "WineASIO:out_1", 201: "WineASIO:out_2",
}
INS = {
    64: f"{SCARLETT_OUT}:playback_FL", 65: f"{SCARLETT_OUT}:playback_FR",
    72: f"{LAPTOP_OUT}:playback_FL", 73: f"{LAPTOP_OUT}:playback_FR",
    210: "WineASIO:in_1", 211: "WineASIO:in_2",
}


class Parse(unittest.TestCase):
    def test_ports_skip_link_lines(self):
        self.assertEqual(audiolink.parse_ports(LINKS)[64], f"{SCARLETT_OUT}:playback_FL")
        self.assertNotIn(94, audiolink.parse_ports(LINKS))

    def test_links_are_output_input_pairs(self):
        self.assertEqual(audiolink.parse_links(LINKS), {(92, 64), (68, 97)})

    def test_device_of(self):
        self.assertEqual(audiolink.device_of(SCARLETT_OUT), audiolink.device_of(SCARLETT_IN))
        self.assertEqual(audiolink.device_of(LAPTOP_IN), "pci-0000_00_1f.3")
        self.assertEqual(audiolink.device_of("bluez_output.x"), "bluez_output.x")


class Routing(unittest.TestCase):
    def test_interface_inputs_beat_default_laptop_mic(self):
        src = audiolink.pick_source(SCARLETT_OUT, [LAPTOP_IN, SCARLETT_IN], LAPTOP_IN)
        self.assertEqual(src, SCARLETT_IN)

    def test_falls_back_to_default_source(self):
        self.assertEqual(audiolink.pick_source("bluez_output.x", [SCARLETT_IN], LAPTOP_IN), LAPTOP_IN)
        self.assertEqual(audiolink.pick_source(None, [], None), None)

    def test_plan_wires_one_device_only(self):
        pairs = audiolink.plan(OUTS, INS, SCARLETT_OUT, SCARLETT_IN)
        self.assertEqual(sorted(pairs), [(68, 210), (69, 211), (200, 64), (201, 65)])

    def test_mono_device(self):
        outs = {1: "mic:capture_MONO", 200: "WineASIO:out_1"}
        ins = {2: "spk:playback_MONO", 210: "WineASIO:in_1", 211: "WineASIO:in_2"}
        self.assertEqual(sorted(audiolink.plan(outs, ins, "spk", "mic")), [(1, 210), (1, 211), (200, 2)])

    def test_pro_audio_aux_channels(self):
        outs = {f"pro:capture_AUX{i}": i for i in range(4)}
        outs = {v + 1: k for k, v in outs.items()} | {200: "WineASIO:out_1", 201: "WineASIO:out_2"}
        ins = {10 + i: f"pro:playback_AUX{i}" for i in (0, 1, 10)} | {210: "WineASIO:in_1", 211: "WineASIO:in_2"}
        self.assertEqual(sorted(audiolink.plan(outs, ins, "pro", "pro")),
                         [(1, 210), (2, 211), (200, 10), (201, 11)])

    def test_no_wineasio_no_links(self):
        self.assertEqual(audiolink.plan({68: OUTS[68]}, {64: INS[64]}, SCARLETT_OUT, SCARLETT_IN), [])

    def test_sync_links_only_missing(self):
        outs_text = "\n".join(f"  {k} {v}" for k, v in OUTS.items())
        ins_text = "\n".join(f"  {k} {v}" for k, v in INS.items())
        links_text = f"  200 WineASIO:out_1\n 300   |->   64 {SCARLETT_OUT}:playback_FL\n"
        calls = []

        def fake(argv):
            calls.append(argv)
            return {("pw-link", "-oI"): outs_text, ("pw-link", "-iI"): ins_text,
                    ("pw-link", "-lI"): links_text}.get(tuple(argv), "")

        with mock.patch.object(audiolink, "_out", side_effect=fake), \
                mock.patch.object(audiolink, "default_node",
                                  side_effect=lambda w: SCARLETT_OUT if w == "SINK" else LAPTOP_IN), \
                mock.patch.dict("os.environ", {}, clear=False):
            self.assertEqual(audiolink.sync_once(), 3)
        made = [c[1:] for c in calls if c[0] == "pw-link" and c[1][0].isdigit()]
        self.assertEqual(sorted(made), [["201", "65"], ["68", "210"], ["69", "211"]])

    def test_main_rejects_bad_args(self):
        self.assertEqual(audiolink.main(["abc"]), 2)


class Env(unittest.TestCase):
    def test_autoconnect_off_only_with_linker(self):
        found = (audio.OWN_DIR, audio.OWN_DIR / "x", audio.OWN_DIR / "y")
        with mock.patch.object(audio, "find_wineasio", return_value=found), \
                mock.patch.object(audio, "legacy_shadow", return_value=None), \
                mock.patch.object(audio, "split_wine", return_value=True):
            with mock.patch.object(audiolink, "available", return_value=True):
                env = {"WINEASIO_NUMBER_OUTPUTS": "8"}
                self.assertTrue(audio.apply_env(env))
                self.assertEqual(env["WINEASIO_CONNECT_TO_HARDWARE"], "0")
                self.assertEqual(env["WINEASIO_NUMBER_OUTPUTS"], "8")  # user/app value wins
            with mock.patch.object(audiolink, "available", return_value=False):
                env = {}
                self.assertTrue(audio.apply_env(env))
                self.assertNotIn("WINEASIO_CONNECT_TO_HARDWARE", env)

    def test_start_linker(self):
        with mock.patch("subprocess.Popen") as popen:
            audio.start_linker(42, {})
            popen.assert_not_called()
            audio.start_linker(42, {"WINEASIO_CONNECT_TO_HARDWARE": "0"})
        argv = popen.call_args.args[0]
        self.assertEqual(argv[1:], ["-m", "winbridge.audiolink", "42"])
        self.assertTrue(popen.call_args.kwargs["start_new_session"])


if __name__ == "__main__":
    unittest.main()
