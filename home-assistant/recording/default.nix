{ config, pkgs, ... }:
let
  ha = config.services.home-assistant.finalPackage;
  ps = ha.python3Packages;
  haPath = "${ha}/${ps.python.sitePackages}:${ha.pythonPath}:${ps.makePythonPath ha.dependencies}";
  replay = pkgs.writeShellApplication {
    name = "assist-replay";
    runtimeInputs = [ pkgs.ffmpeg-headless ];
    text = ''
      export PYTHONPATH=${haPath}
      exec ${ps.python.interpreter} ${./replay.py} "$@"
    '';
  };
in
{
  systemd.services.home-assistant = {
    environment = {
      VOICE_ARCHIVE_DIR = "/var/lib/assist-recordings";
      VOICE_ARCHIVE_BUILD = builtins.toJSON {
        homeAssistant = toString ha;
        qwen = toString ../qwen-asr.py;
        ollama = toString config.services.ollama.package;
        kokoro = toString config.system.build.kokoro-wyoming;
      };
    };
    serviceConfig = {
      StateDirectory = [ "assist-recordings" ];
      StateDirectoryMode = "0700";
    };
  };
  system.build.assist-replay = replay;
  environment.systemPackages = [
    replay
    (pkgs.writeShellApplication {
      name = "assist-replay-asr";
      text = ''
        export HF_HOME=/var/lib/qwen-asr/huggingface
        exec ${config.system.build.qwen-asr-python}/bin/python ${../.}/qwen-asr.py --replay "$@"
      '';
    })
  ];

  system.build.voice-archive-tests =
    pkgs.runCommand "voice-archive-tests"
      {
        nativeBuildInputs = [ pkgs.ffmpeg-headless ];
        PYTHONPATH = haPath;
      }
      ''
        export HOME="$PWD"
        ${ps.python.interpreter} ${./.}/test_archive.py
        ${ps.python.interpreter} ${../.}/test_qwen_asr.py
        touch "$out"
      '';
}
