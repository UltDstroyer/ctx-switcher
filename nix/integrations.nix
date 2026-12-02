{ lib, pkgs, cfg }:

let
  adapters = import ../adapters { inherit pkgs; };

  selected =
    lib.optionals cfg.integrations.firefox.enable [ adapters.firefox ]
    ++ lib.optionals cfg.integrations.obsidian.enable [ adapters.obsidian ]
    ++ lib.optionals cfg.integrations.vscode.enable [ adapters.vscode ]
    ++ lib.optionals cfg.integrations.kde.enable [ adapters.kde ]
    ++ lib.optionals cfg.integrations.kde.workspaceSwitching [ adapters.workspace-kde ]
    ++ lib.optionals cfg.integrations.terminal.enable [ adapters.workspace-tmux ]
    ++ lib.optionals (cfg.integrations.kde.workspaceSwitching && cfg.integrations.terminal.enable) [
      pkgs.kdePackages.konsole
    ];
in
{
  inherit adapters selected;
  path = lib.makeBinPath selected;
}
