# Ultrasound-live-organ-detection

Watch live ultrasound in the browser with abdominal organ detection: **Clarius → Triton → browser**.

![Demo: the page connects, marks a kidney, then switches to the gallbladder model with a mask and measurement lines](docs/demo.gif)

*Recorded with `make demo`: the images and the AI results are simulated. No patient images are shown.*

The app does not store patient records or images, and sends data nowhere except the Triton server you configure. Images are kept in memory only.

The backend is Python (FastAPI), the page is React. You need [uv](https://docs.astral.sh/uv/) and Node.js 22.12 or later. uv installs a suitable Python by itself.

```bash
make setup
```

## Try it without a device

```bash
make demo
```

Open http://127.0.0.1:8788, enter any IP and port, then click **Connect**. To send the simulated images to a real Triton server instead:

```bash
TRITON_URL=localhost:8001 uv run --project backend ultrasound-live --demo-source
```

## Run with a real Clarius probe

Supports macOS arm64 and Linux arm64. Download the Cast SDK once (on Linux this also needs gcc and patchelf), then start:

```bash
bash tools/setup-cast.sh
TRITON_URL=localhost:8001 make run
```

1. Turn on the probe in the Clarius App and allow Cast.
2. Connect the computer running this app to the same network as the probe. It must also be able to reach Triton.
3. Enter the Cast IP and port shown in the Clarius App, then click **Connect**. If the connection drops, the app retries every 5 seconds.

## Triton models

| Button on the page | Model name |
| --- | --- |
| Kidney, liver, spleen | `organs_inference_pipeline` |
| Gallbladder, LLD (left lateral decubitus) | `acr_gallbladder_lld_pipeline_orchestrator` |
| Gallbladder, supine | `acr_gallbladder_supine_pipeline_orchestrator` |

The input is a JPEG image in the `raw_images` tensor. The output is JSON in `results_json`, either schema v2 (a list with one entry per image) or the older format (an object keyed `"0"`).

## Configuration

| Variable | Default | Meaning |
| --- | --- | --- |
| `TRITON_URL` | `localhost:8001` | Triton gRPC address |
| `TRITON_USE_TLS` | `false` | Enable TLS |
| `TRITON_USERNAME`, `TRITON_PASSWORD` | | Basic auth, only used with TLS |
| `TRITON_CA_FILE`, `TRITON_TLS_SKIP_VERIFY` | | Trust only this CA, or accept whatever certificate the server shows |
| `TRITON_TIMEOUT` | `5s` | Time limit for one inference, in seconds |
| `LIVEVIEW_LISTEN` | `127.0.0.1:8788` | Web page address |
| `LIVEVIEW_PASSWORD` | | Required when other machines can connect, for example `LIVEVIEW_LISTEN=0.0.0.0:8788` |
| `LIVEVIEW_SDK_DIR` | `.data/liveview` | Working directory for the Clarius SDK |

The page is served over HTTP. To expose it outside a trusted local network, put it behind a reverse proxy with HTTPS.

All viewers share one probe and one model: when anyone changes the model, it changes for everyone.

## Performance

Measured on 2026-12-28 with `make bench`: app on an Apple M4, Triton on an NVIDIA GB10 reached over a VPN. The images are 640×480, generated, and give a result in every frame. **The GPU was shared with other workloads during the test**, so an idle server should be faster.

| Request | p50 ms | p95 ms | Max ms | Requests/s |
| --- | --- | --- | --- | --- |
| Health check (network only) | 61 | 63 | 63 | |
| `organs_inference_pipeline` | 314 | 514 | 645 | 2.9 |
| `acr_gallbladder_lld_pipeline_orchestrator` | 124 | 142 | 162 | 8.1 |
| `acr_gallbladder_supine_pipeline_orchestrator` | 117 | 170 | 199 | 8.3 |

60 requests per model, one at a time, after 5 warm-up requests. Times include the network.

| Live stream, 20 s, kidney model | Result |
| --- | --- |
| Frames delivered per second (source: 15) | 14.8 |
| Frames analyzed per second | 3.0 |
| Capture to WebSocket client, p50 / p95 | 1 / 1 ms |
| Capture to AI result, p50 / p95 | 291 / 515 ms |
| Frames with an AI overlay | 58% |

Slow inference does not slow the picture down: the AI skips to the newest frame, and the page hides a result once the picture is more than 500 ms past the analyzed frame. That is why the overlay flickers at this latency; **Show only analyzed frames** avoids it.

Results vary with the load on the server: a run a few minutes earlier gave a p50 of 375 ms for the kidney model and an overlay on 43% of frames. These numbers measure speed only (see [Accuracy](#accuracy) for detection quality) and do not include a real probe or drawing in the browser.

## Accuracy

These figures come from the training records of the deployed models. They were **not measured by this app**, and this repository does not train the models.

### Organ detector

YOLO11l, 7 classes, first stage of `organs_inference_pipeline`. Trained for 50 epochs on 3,086 images. Validation set: 215 images, 264 boxes.

| Precision | Recall | mAP50 | mAP50-95 |
| --- | --- | --- | --- |
| 0.953 | 0.942 | 0.968 | 0.760 |

| Organ | Validation boxes | AP50 |
| --- | --- | --- |
| Bladder | 15 | 0.995 |
| Gallbladder | 18 | 0.992 |
| Heart | 54 | 0.995 |
| Kidney | 109 | 0.994 |
| Liver | 21 | 0.995 |
| Lung | 31 | 0.813 |
| Spleen | 16 | 0.995 |

**Read these as optimistic.** 67 of the 215 validation images (31%) share their source image with a training image, as differently augmented copies. The same validation set was used to choose the checkpoint, and most organs have few boxes. Expect lower scores on a new probe or patient group.

### Kidney findings

YOLO26m, 7 finding classes, run on the kidney crop.

| Precision | Recall | mAP50 |
| --- | --- | --- |
| 0.78 | 0.32 | 0.34 |

Recall is low: the model misses about two of every three labelled findings. An empty result does not mean a healthy kidney.

### Not available

There are no accuracy figures here for the stone heatmap, the gallbladder mask against manual outlines, or the gallbladder measurements against calipers. Do not use any output for diagnosis.

## Development

| Command | What it does |
| --- | --- |
| `make dev` | Page with hot reload on http://127.0.0.1:5173. Run `make demo` or `make run` in another terminal. |
| `make test` | Lint and tests for the backend and the page |
| `make bench` | Latency and frame rate with a real Triton, in about a minute: `TRITON_URL=host:8001 make bench` |
| `make proto` | Regenerate the Triton client after editing `triton.proto` |

`make run` and `make demo` serve the page built by `make setup`. After changing the page, run `npm run build` in `frontend`.

- `backend/ultrasound_live/service.py`: keeps the probe and Triton connected
- `backend/ultrasound_live/clarius.py`: Clarius Cast SDK, called through `ctypes`
- `backend/ultrasound_live/detector.py`: Triton client and the simulated AI
- `backend/ultrasound_live/server.py`: HTTP and WebSocket API, login
- `frontend/src`: React page
