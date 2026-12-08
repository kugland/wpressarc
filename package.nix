{
  lib,
  stdenvNoCC,
  python3,
}:
stdenvNoCC.mkDerivation {
  pname = "wpressarc";
  version = "2025-12-09";
  src = lib.fileset.toSource {
    root = ./.;
    fileset = lib.fileset.unions [./wpressarc ./test.py ./test.sh ./test_assets];
  };
  buildInputs = [python3];
  # Patch the shebang before checkPhase: /usr/bin/env is not available in
  # the build sandbox.
  postPatch = "patchShebangs --host wpressarc";
  nativeCheckInputs = [python3];
  checkPhase = ''
    runHook preCheck

    bash test.sh

    runHook postCheck
  '';
  doCheck = true;
  installPhase = ''
    runHook preInstall

    mkdir -p $out/bin
    install -m755 wpressarc $out/bin/wpressarc

    runHook postInstall
  '';
  meta = with lib; {
    description = "Convert ai1wm wpress archives to and from tar archives";
    homepage = "https://github.com/kugland/wpressarc";
    license = licenses.mit;
    maintainers = [maintainers.kugland];
    platforms = platforms.all;
    mainProgram = "wpressarc";
  };
}
