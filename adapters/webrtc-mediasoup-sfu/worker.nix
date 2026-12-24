# mediasoup's own release build of its SFU process, which npm would download unchecked.
{ stdenvNoCC, fetchurl }:
let
  # From the npm lock, so that updating one without the other's hash fails.
  version =
    (builtins.fromJSON (builtins.readFile ./package-lock.json))
    .packages."node_modules/mediasoup".version;
  # The build for Linux 6, whatever kernel this host runs, so that every host measures the same one.
  release =
    {
      x86_64-linux = {
        arch = "x64";
        sha256 = "70de4904bcbe1688264be3f5ce8f925aa8edb0df31a09a200180178e4c85d2f0";
      };
      aarch64-linux = {
        arch = "arm64";
        sha256 = "acfb2c85a65aa37e54d1c1865b37a0e12bcfca1159f0cdc20346d01cd1eb886b";
      };
    }
    .${stdenvNoCC.hostPlatform.system};
in
stdenvNoCC.mkDerivation {
  pname = "mediasoup-worker";
  inherit version;
  src = fetchurl {
    url = "https://github.com/versatica/mediasoup/releases/download/${version}/mediasoup-worker-${version}-linux-${release.arch}-kernel6.tgz";
    inherit (release) sha256;
  };
  sourceRoot = ".";
  # Keep the released bytes.
  dontFixup = true;
  installPhase = "install -Dm755 mediasoup-worker $out/bin/mediasoup-worker";
}
