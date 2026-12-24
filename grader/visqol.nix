{
  stdenv,
  fetchurl,
  pkg-config,
  protobuf,
  abseil-cpp,
  armadillo,
  libsvm,
  pffft,
  makeWrapper,
}:

# Build without Bazel fetching TensorFlow, which only the optional lattice speech model needs.
# Speech mode uses Google's own exponential fit instead.
stdenv.mkDerivation {
  pname = "visqol";
  version = "3.3.3";
  src = fetchurl {
    url = "https://codeload.github.com/google/visqol/tar.gz/refs/tags/v3.3.3";
    name = "visqol-3.3.3.tar.gz";
    hash = "sha256-vOawd7VG8/OERYGTzGVz8puUxamVocnnV181rZeR+/A=";
  };
  nativeBuildInputs = [
    pkg-config
    protobuf
    makeWrapper
  ];
  buildInputs = [
    protobuf
    abseil-cpp
    armadillo
    libsvm
    pffft
  ];
  postPatch = ''
    rm src/{tflite_quality_mapper,visqol_api}.cc
    sed -i "s/^  AMatrix<T>(/  AMatrix(/" src/include/amatrix.h
    sed -i '/#include "tflite_quality_mapper.h"/d; /sim_to_qual_ = .*TFLiteQualityMapper/,+1c\      return absl::UnimplementedError("no speech lattice model");
    ' src/visqol_manager.cc
    sed -i 's/absl::make_unique/std::make_unique/g' src/{envelope,visqol_manager,xcorr}.cc
  '';
  buildPhase = ''
    protoc --cpp_out=. src/proto/similarity_result.proto
    export CXXFLAGS="-O2 -std=c++20 -I. -Isrc/include -I${pffft}/include/pffft"
    make -j"$NIX_BUILD_CORES" -f /dev/null $(printf '%s\n' src/*.cc src/proto/*.cc | sed 's/\.cc$/.o/')
    $CXX -o visqol src/*.o src/proto/*.o -larmadillo -lsvm -lpffft \
      $(pkg-config --libs protobuf absl_flags_parse absl_flags_usage absl_statusor)
  '';
  doCheck = true;
  checkPhase = ''
    cd testdata/conformance_testdata_subset
    ../../visqol --nouse_lattice_model --similarity_to_quality_model ../../model/libsvm_nu_svr_model.txt \
      --reference_file guitar48_stereo.wav --degraded_file guitar48_stereo_64kbps_aac.wav --results_csv scores.csv
    # Upstream conformance.h and conformance_test.cc, 48 kHz audio mode.
    awk -F, 'NR==2 { d = $3 - 4.349722308064298; ok = d*d < 1e-8 } END { exit !ok }' scores.csv
    # Google's 16 kHz speech mode with the exponential fit.
    cd ../clean_speech
    ../../visqol --nouse_lattice_model --use_speech_mode --similarity_to_quality_model ../../model/libsvm_nu_svr_model.txt \
      --reference_file CA01_01.wav --degraded_file transcoded_CA01_01.wav --results_csv scores.csv
    awk -F, 'NR==2 { d = $3 - 3.374505555111911; ok = d*d < 1e-8 } END { exit !ok }' scores.csv
    cd ../..
  '';
  installPhase = ''
    install -Dm755 visqol "$out/bin/visqol"
    install -Dm644 model/libsvm_nu_svr_model.txt "$out/model.txt"
    wrapProgram "$out/bin/visqol" --add-flags "--nouse_lattice_model --similarity_to_quality_model $out/model.txt"
  '';
}
