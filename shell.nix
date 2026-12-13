{
  pkgs ? let
    lock = builtins.fromJSON (builtins.readFile ./flake.lock);
    source = lock.nodes.nixpkgs.locked;
  in
    import (builtins.fetchTarball {
      inherit (source) url;
      sha256 = source.narHash;
    }) {},
}:

let
  python = pkgs.python3.withPackages (packages: with packages; [
    beautifulsoup4
    tinycss2
  ]);
in
pkgs.mkShell {
  packages = [
    python
    pkgs.uv
    pkgs.calibre
    pkgs.epubcheck
    pkgs.gh
  ];

  QT_QPA_PLATFORM = "offscreen";
}
