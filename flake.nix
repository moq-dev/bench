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
    # Playwright 1.66.1 with Chromium 161, whose WebTransport.getStats() needs no flag, from
    # https://github.com/NixOS/nixpkgs/pull/604659. Delete this input and its overlay once the
    # pinned nixpkgs has playwright-driver 1.66.1 or newer.
    nixpkgs-playwright = {
      url = "github:NixOS/nixpkgs/b3b4dd148aaef7e5ce69bcd0e38550c4d5ce8f85";
      flake = false;
    };

    quest = {
      url = "github:kixel-ai/quest";
      inputs.flake-utils.follows = "moq/flake-utils";
    };
  };

  outputs =
    {
      self,
      nixpkgs,
      nixpkgs-playwright,
      quest,
      moq,
    }:
    let
      playwrightOverlay = final: _: {
        playwright-driver =
          (final.callPackage "${nixpkgs-playwright}/pkgs/development/web/playwright/driver.nix" { })
          .playwright-core;
      };
    in
    quest.lib.mkFlake {
      inherit self nixpkgs;
      systems = [
        "x86_64-linux"
        "aarch64-linux"
        "aarch64-darwin"
      ];
      overlays = [ playwrightOverlay ];
      # Keep the benchmark's nixpkgs toolchains and custom Python environment.
      rust = false;
      ts = false;
      python = false;

      perSystem =
        { pkgs, system, ... }:
        let
          PLAYWRIGHT_BROWSERS_PATH = "${pkgs.playwright-driver.browsers.override {
            withFirefox = false;
            withWebkit = false;
            withChromiumHeadlessShell = false;
          }}";
          # Enable moq's pure-Rust H.264 encoder on GPU-less hosts.
          moq-cli = moq.packages.${system}.moq.overrideAttrs (
            old:
            let
              feature = "kodecs-h264-encode";
              buildFeatures = old.buildFeatures ++ [ feature ];
              flags = features: "--features ${pkgs.lib.concatStringsSep "," features}";
            in
            {
              inherit buildFeatures;
              # Before moq#14524 the build phase embeds the original features. Delete this once the
              # pin is newer. Only this attribute may read old.buildPhase, which newer revisions
              # derive from the final buildFeatures.
              buildPhase =
                if pkgs.lib.hasInfix feature old.buildPhase then
                  old.buildPhase
                else
                  assert pkgs.lib.hasInfix (flags old.buildFeatures) old.buildPhase;
                  pkgs.lib.replaceString (flags old.buildFeatures) (flags buildFeatures) old.buildPhase;
            }
          );
          # The modules are fixed-output, so they only fit the lockfile they were hashed from. An
          # overridden moq with another lockfile supplies its own installed node_modules, which
          # adapters/moq-js-build requires.
          moq-modules = pkgs.callPackage ./adapters/voice-moq-js/package.nix { inherit moq; };
          moq-pinned = moq.narHash == (pkgs.lib.importJSON ./flake.lock).nodes.moq.locked.narHash;
          moq-native = pkgs.runCommand "moq-native" { } ''
            mkdir -p $out/bin
            ln -s ${moq-cli}/bin/moq ${moq.packages.${system}.moq-relay}/bin/moq-relay $out/bin/
            printf %s ${moq.rev or "unpinned"} > $out/revision
          '';
        in
        {
          shell = {
            inherit PLAYWRIGHT_BROWSERS_PATH;
            BENCH_MOQ_NATIVE = moq-native;
            BENCH_PLAYWRIGHT = pkgs.playwright-driver;
            BENCH_LIVEKIT_CLIENT = pkgs.callPackage ./adapters/webrtc-livekit-sfu/client.nix { };
            BENCH_HLS_JS = pkgs.callPackage ./adapters/hls-js.nix { };
            BENCH_MEDIASOUP_SFU = pkgs.callPackage ./adapters/webrtc-mediasoup-sfu/package.nix { };
            # The Voice AEC room runs a private daemon, and Chromium and Python load its client library.
            BENCH_PULSE_LIB = "${pkgs.libpulseaudio}/lib";
            # JS bundles are built offline by adapters/*/build into the checkout.
            BENCH_MOQ_SRC = moq.outPath;
            BENCH_MOQ_MODULES =
              if moq-modules.lockMatches then
                moq-modules
              else if moq-pinned then
                throw "adapters/voice-moq-js/package.nix: update lockHash and outputHash for the pinned moq"
              else
                moq.outPath;
            BENCH_MOQ_LIBAV = moq.packages.${system}.moq-libav;
            BENCH_MOQ_REVISION = moq.rev or "unpinned";
            GRADER_FONT = "${pkgs.dejavu_fonts}/share/fonts/truetype/DejaVuSansMono.ttf";
            MEDIASOUP_WORKER_BIN = pkgs.lib.optionalString pkgs.stdenv.hostPlatform.isLinux "${
              pkgs.callPackage ./adapters/webrtc-mediasoup-sfu/worker.nix { }
            }/bin/mediasoup-worker";
            shellHook = pkgs.lib.optionalString (!pkgs.stdenv.hostPlatform.isLinux) ''
              echo "bench: runner requires Linux kernel >= 6.13 with unprivileged netns and tc netem."
              echo "bench: site, publish, and non-netem unit tests run locally on this host."
            '';
            packages =
              with pkgs;
              [
                age
                bun
                go
                nodejs_24
                esbuild
                brotli
                openssl
                util-linux
                (python3.withPackages (ps: [
                  ps.boto3
                  ps.numpy
                  ps.pillow
                  ps.psutil
                  ps.onnxruntime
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
              ]
              ++ lib.optionals stdenv.hostPlatform.isLinux [
                iproute2
                (callPackage ./adapters/webrtc-livekit-sfu/server.nix { })
              ];
          };

          # Upload, site build and their tests.
          devShells.publish = pkgs.mkShellNoCC {
            BENCH_MOQ_SRC = moq.outPath;
            BENCH_MOQ_MODULES = moq-modules;
            BENCH_MOQ_LIBAV = moq.packages.${system}.moq-libav;
            BENCH_MOQ_REVISION = moq.rev or "unpinned";
            BENCH_LIVEKIT_CLIENT = pkgs.callPackage ./adapters/webrtc-livekit-sfu/client.nix { };
            BENCH_HLS_JS = pkgs.callPackage ./adapters/hls-js.nix { };
            packages = with pkgs; [
              age
              bun
              nodejs_24
              esbuild
              brotli
              jq
              # Both publish and site tests render synthetic clips with drawtext and libx264.
              ffmpeg-headless
              git
              (python3.withPackages (ps: [
                ps.boto3
                ps.numpy
                ps.psutil
                ps.tomli-w
              ]))
            ];
          };

          # The deploy job only needs the Worker source and the built assets.
          devShells.deploy = pkgs.mkShellNoCC {
            packages = [ pkgs.wrangler ];
          };
        };
    };
}
