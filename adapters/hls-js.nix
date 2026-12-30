{ stdenvNoCC, fetchurl }:
let
  archive = fetchurl {
    url = "https://registry.npmjs.org/hls.js/-/hls.js-1.7.5.tgz";
    hash = "sha256-q83cdohRxF1wr7Ptremz5aIwfi2DgCMkRrDVEHPhoU4=";
  };
in
stdenvNoCC.mkDerivation {
  pname = "hls.js";
  version = "1.7.5";
  src = archive;
  dontBuild = true;
  installPhase = ''
    mkdir -p $out
    tar xf $src --strip-components=1 -C $out
  '';
}
