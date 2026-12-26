{
  description = "moq-dev/bench - open-source media transport benchmark suite and index";

  nixConfig = {
    extra-substituters = [
      "https://nix.moq.dev"
      "https://nix.kixel.quest"
    ];
    extra-trusted-public-keys = [
      "nix.moq.dev-1:BZ0DtCypDFv1ESX3hxuB42yc0vitSA1YHojSmVwB5bk="
      "nix.kixel.quest-2:VxG5pPqlpBKsAoH+pudaBvTehL5DRBbkMtblKZnK8qY="
    ];
    fallback = true;
  };

  inputs = {
    moq.url = "github:moq-dev/moq";
    # quest's nixpkgs, so every repository's dev shell gets the same C compiler and mbx
    # shares build scripts, proc-macros, and the crates built on them across repositories.
    nixpkgs.follows = "quest/nixpkgs";
    flake-utils.follows = "moq/flake-utils";
    # Playwright 1.66.1 with Chromium 161, whose WebTransport.getStats() needs no flag, from
    # https://github.com/NixOS/nixpkgs/pull/604659. Delete this input and its overlay once the
    # pinned nixpkgs has playwright-driver 1.66.1 or newer.
    nixpkgs-playwright = {
      url = "github:NixOS/nixpkgs/b3b4dd148aaef7e5ce69bcd0e38550c4d5ce8f85";
      flake = false;
    };

    quest = {
      url = "github:kixel-ai/quest";
      inputs.flake-utils.follows = "flake-utils";
      inputs.nixpkgs-bun.follows = "nixpkgs";
    };
  };

  outputs =
    {
      nixpkgs,
      nixpkgs-playwright,
      flake-utils,
      moq,
      ...
    }:
    flake-utils.lib.eachSystem [ "x86_64-linux" "aarch64-linux" "aarch64-darwin" ] (
      system:
      let
        pkgs = import nixpkgs {
          inherit system;
          overlays = [
            (final: _: {
              playwright-driver =
                (final.callPackage "${nixpkgs-playwright}/pkgs/development/web/playwright/driver.nix" { })
                .playwright-core;
            })
          ];
        };
        PLAYWRIGHT_BROWSERS_PATH = "${pkgs.playwright-driver.browsers.override {
          withFirefox = false;
          withWebkit = false;
          withChromiumHeadlessShell = false;
        }}";
        # Upstream's own opt-in feature. Its default build has no software H.264 encoder for GPU-less hosts.
        moq-cli = moq.packages.${system}.moq.override {
          features = [
            "default"
            "jemalloc"
            "kodecs-h264-encode"
          ];
        };
        voice-moq-js = pkgs.callPackage ./adapters/voice-moq-js/package.nix {
          inherit moq;
          inherit (moq.packages.${system}) moq-libav;
        };
        moq-native = pkgs.runCommand "moq-native" { } ''
          mkdir -p $out/bin
          ln -s ${moq-cli}/bin/moq ${moq.packages.${system}.moq-relay}/bin/moq-relay $out/bin/
          printf %s ${moq.rev or "unpinned"} > $out/revision
        '';
      in
      {
        devShells.default = pkgs.mkShell {
          inherit PLAYWRIGHT_BROWSERS_PATH;
          BENCH_MOQ_NATIVE = moq-native;
          BENCH_PLAYWRIGHT = pkgs.playwright-driver;
          BENCH_LIVEKIT_CLIENT = pkgs.callPackage ./adapters/webrtc-livekit-sfu/client.nix { };
          BENCH_MEDIASOUP_SFU = pkgs.callPackage ./adapters/webrtc-mediasoup-sfu/package.nix { };
          # The Voice AEC room runs a private daemon, and Chromium and Python load its client library.
          BENCH_PULSE_LIB = "${pkgs.libpulseaudio}/lib";
          BENCH_VOICE_MOQ_JS = voice-moq-js;
          BENCH_MOQ_JS_RELAY = pkgs.callPackage ./adapters/moq-js-relay/package.nix {
            inherit moq;
            inherit (moq.packages.${system}) moq-libav;
            inherit (voice-moq-js) workspace modules;
          };
          GRADER_FONT = "${pkgs.dejavu_fonts}/share/fonts/truetype/DejaVuSansMono.ttf";
          shellHook = ''
            # Keep the shared mbx Cargo cache in front of the toolchain Cargo.
            status=$(mbx setup --status 2>/dev/null || true)
            shim=$(printf '%s\n' "$status" | sed -n '1s/.*: //p')
            if [ -x "$shim" ]; then
              export PATH="$(dirname "$shim"):$PATH"
            fi
            QUEST_DEV_SHELL=$PWD
            while [ ! -f "$QUEST_DEV_SHELL/flake.nix" ] && [ "$QUEST_DEV_SHELL" != / ]; do
              QUEST_DEV_SHELL=$(dirname "$QUEST_DEV_SHELL")
            done
            if [ -f "$QUEST_DEV_SHELL/flake.nix" ]; then
              export QUEST_DEV_SHELL
            else
              unset QUEST_DEV_SHELL
            fi
          '';
          MEDIASOUP_WORKER_BIN = pkgs.lib.optionalString pkgs.stdenv.hostPlatform.isLinux "${
            pkgs.callPackage ./adapters/webrtc-mediasoup-sfu/worker.nix { }
          }/bin/mediasoup-worker";
          packages = pkgs.lib.optionals pkgs.stdenv.hostPlatform.isLinux [
            pkgs.iproute2
            (pkgs.callPackage ./adapters/webrtc-livekit-sfu/server.nix { })
          ];
          nativeBuildInputs = with pkgs; [
            age
            bun
            go
            nodejs_24
            just
            git
            openssl
            util-linux
            (python3.withPackages (ps: [
              ps.boto3
              ps.numpy
              ps.pillow
              ps.psutil
              ps.sherpa-onnx
              ps.tomli-w
            ]))
            sherpa-onnx
            (callPackage ./grader/visqol.nix { })
            ffmpeg-full
            cargo
            rustc
            rustfmt
            pkg-config
            libopus
            pulseaudio
            moq-native
          ];
        };

        # Only what a job with a write token runs, for a machine that starts empty each time.
        devShells.publish = pkgs.mkShellNoCC {
          packages = with pkgs; [
            age
            bun
            nodejs_24
            git
            (python3.withPackages (ps: [
              ps.boto3
              ps.numpy
              ps.psutil
              ps.tomli-w
            ]))
          ];
        };

        formatter = pkgs.nixfmt-tree;
      }
    );
}
