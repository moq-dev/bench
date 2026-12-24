{ stdenvNoCC, fetchurl }:
let
  version = "1.14.1";
  release =
    {
      x86_64-linux = {
        arch = "amd64";
        sha256 = "29343c0fec9fd0ef87e68fd339eb7aae4b8c9c22217db7b5695bb0290f91eb54";
      };
      aarch64-linux = {
        arch = "arm64";
        sha256 = "b1c0e69aee187f43b31bf819abd269458a1d592cea10a6b2e7b839739740d21b";
      };
    }
    .${stdenvNoCC.hostPlatform.system};
in
stdenvNoCC.mkDerivation {
  pname = "livekit-server";
  inherit version;
  src = fetchurl {
    url = "https://github.com/livekit/livekit/releases/download/v${version}/livekit_${version}_linux_${release.arch}.tar.gz";
    inherit (release) sha256;
  };
  sourceRoot = ".";
  installPhase = "install -Dm755 livekit-server $out/bin/livekit-server";
}
