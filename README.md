# Bebezão Cuts

Editor local de lyric video / notícia curta: motor Python (stdlib pura) + FFmpeg
do Açoguibo (`acoguibo/bebezoescuts`), com a UI/UX e os recursos do Bebezão
Cuts (Bugs-Appettit) portados para este fork — este é o Bebezão principal.

## Rodar

- **Release pronta** (sem instalar nada): baixe na aba Releases do
  GitHub — `bebezao-cuts-windows-x64.exe`, `bebezao-cuts-linux-x64`
  (`chmod +x` antes) ou `bebezao-cuts-android-arm64.apk`. No desktop,
  clique duplo abre a interface no navegador e os dados ficam em
  `bebezao-cuts-dados/` ao lado do executável.
- Código-fonte, Windows: `abrir-ui.bat` (pasta contida, ex. `E:\BebezaoCUTS`)
- Código-fonte, Linux/macOS: `./run.sh` (precisa `python3` e `ffmpeg`/`ffprobe` no PATH)

Abre em `http://127.0.0.1:8765`. Pastas: `musicas/` (áudio + .srt),
`brutos/` (vídeos/fotos de fundo), `assets/` (capas + fontes),
`renders/` (saída), `presets/` (presets de estilo), `cache/`, `temp/`.

## O que tem

- Motor do Açoguibo preservado: cortes SRT/kick/híbrido, anti-corte sujo,
  Modo Anime A→B (direções incl. verticais, frequência), perfis Projeto 1
  (9:16 Turbo + CTA Spotify) e Projeto 2 (4:5 minimalista), presets salvos
  do usuário, monitor SSE com progresso/ETA/log, cache de cenas/áudio.
- Portado do Bebezão (Bugs-Appettit): presets de estilo (I won't kinetic,
  Yabujin aesthetic lo-fi 1616, notícia limpa, mapa/rota, timelapse, void
  spotlight, motion premium, Açoguibo, Rosário, padrão) com descrição/custo;
  legenda semântica
  (`**palavra**`), progressiva e kinetic palavra por palavra (cores/emoji
  opcionais); efeitos pixelate/nitidez/grão/flash/salto/boom/shake/squash/
  zoom; letra colada (.txt/.srt/.lrc) + sincronização Whisper opcional +
  tabela editável + exportar SRT; importação YouTube por URL (yt-dlp
  opcional); enquadramento manual X/Y/zoom/esticar + centro na pessoa
  (YOLO opcional, fallback honesto); preview vivo; plano de cache de
  render; temas iOS moderno/skeuomorphic, macOS Aqua, BeOS, GNOME com
  aparência Auto/Claro/Escuro, vidro, tab bar mobile, selects iOS;
  headers de segurança e upload com whitelist/teto.
- **Aba Pro — timeline multitrilha**: clipes de vídeo na mão (arrastar,
  trim, dividir no playhead, velocidade, cortes automáticos), trilha de
  legenda, zoom por keyframes (linear/suave/seco), trilha de SFX com
  volume, preview com playhead/legenda/zoom e fila de render (um por
  vez, cancelar na fila). Ligada, a timeline manda no render; desligada,
  vale o automático.
- Opcionais (sem eles o núcleo roda igual): `yt-dlp` p/ YouTube,
  `faster-whisper` p/ sincronizar letra — no executável, se o Whisper
  estiver instalado no Python do sistema (`pip install faster-whisper`),
  ele é detectado e usado via subprocesso; `ultralytics` p/ YOLO.

## Licença

GPL-3.0 (ver `LICENSE`). Motor original do Açoguibo; o repositório upstream
não traz arquivo de licença — combinado aqui sob GPL-3.0 por decisão do dono
do fork. Fontes em `assets/fonts/` mantêm as licenças dos autores
(ver `assets/fonts/README.md`); InterVariable sob SIL OFL 1.1
(`ui/fonts/Inter-LICENSE.txt`).

## Android (APK)

O fork também roda no celular: Chaquopy embute o Python, o `server.py`
sobe em `127.0.0.1:8765` dentro do app e a interface abre na WebView —
mesmo código do desktop, dados no filesDir do app, ffmpeg/ffprobe
arm64 dentro do APK. Build pelo GitHub Actions
(`.github/workflows/release.yml`, manual ou tag `v*` — a tag publica
a Release com APK + .exe + executável Linux), com a
assinatura estável dos secrets `BEBEZAO_*` — mesmo `applicationId` e
chave do Bebezão antigo, instala por cima. Local: `python
packaging/prepare_android.py` + ffmpeg arm64 em
`android/app/src/main/jniLibs/arm64-v8a/` (`libffmpeg.so`/`libffprobe.so`)
+ `./gradlew assembleDebug` em `android/`.
