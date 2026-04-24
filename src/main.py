from datetime import datetime, timedelta
from pathlib import Path
import warnings
import os
import logging
import sys
import pandas as pd

# Hydra and OmegaConf imports
import hydra
from omegaconf import DictConfig

sys.path.append(str(Path(__file__).parent.parent.absolute()))

# Custom imports
import utils as utils
import nvr as nvr

# Ignore warnings
warnings.filterwarnings("ignore")

# Root directory
root_dir = Path(__file__).parent.parent.absolute()


@hydra.main(version_base=None, config_path="../config", config_name="main")
def main(cfg: DictConfig) -> None:

    # Clear the hydra config cache
    utils.clear_hydra_cache()

    # Convert year, month, day to integers
    year = int(cfg.NVR.year)
    month = int(cfg.NVR.month)
    day = int(cfg.NVR.day)

    # Define cameras being transferred to NVR2 — exclude from local processing
    camera_macs_to_transfer = [
        #"F4E2C679D61A",  # G5Bullet_43
        #"F4E2C679D63B",  # G5Bullet_48
    ]

    # Get cameras to process locally
    cams = [(camera_name, cam_mac_address)
            for camera_name, cam_mac_address in cfg.cams.items()
            if cam_mac_address not in camera_macs_to_transfer]

    date_str = datetime(year, month, day).strftime("%Y-%m-%d")

    # =========================================================================
    # STEP 1 — Convert .ubv files to .mp4 using remux
    # =========================================================================
    for camera_name, cam_mac_address in cams:
        logger = utils.logger_setup(
            "main",
            root_dir / cfg.NVR.logger_dir / camera_name / f"{date_str}.log"
        )

        utils.log_separator(logger)
        logger.info(f"::: Converting camera {camera_name} :::")
        utils.log_separator(logger)

        try:
            nvr.convert_single_camera_remux(
                cfg=cfg,
                logger=logger,
                year=year,
                month=month,
                day=day,
                camera_name=camera_name,
                cam_mac_address=cam_mac_address
            )
        except Exception as e:
            logger.error(f"Error converting camera {camera_name}: {e}")
            continue

    # =========================================================================
    # STEP 2 — Extract frames and build output video + CSV
    # =========================================================================
    for camera_name, _ in cams:
        src_dir = root_dir / cfg.NVR.dst_dir / f"{year}-{month:02}-{day:02}" / camera_name
        dst_dir = root_dir / cfg.NVR.dst_dir_videos / f"{year}-{month:02}-{day:02}" / camera_name

        logger = utils.logger_setup(
            "main",
            root_dir / cfg.NVR.logger_dir / camera_name / f"{date_str}.log"
        )

        # Check source directory
        if not src_dir.exists():
            logger.error(f"Source directory {src_dir} does not exist")
            continue

        # Create destination directory
        dst_dir.mkdir(parents=True, exist_ok=True)

        # Find remuxed MP4 files
        mp4_files = nvr.find_mp4_files(src_dir)

        if not mp4_files:
            logger.warning(f"No MP4 files found in {src_dir}")
            continue

        logger.info(f"Found {len(mp4_files)} MP4 files for {camera_name}")

        fn = 0
        video_writer = None
        frame_width, frame_height = None, None
        all_frame_data = []

        for mp4_file in mp4_files:
            logger.info(f"::: Processing {Path(mp4_file).name} :::")

            try:
                frame_numbers, frame_dates = nvr.process_frame_data_from_mp4(mp4_file)

                fn, video_writer, frame_width, frame_height, frame_data = nvr.extract_frames_to_video_and_csv(
                    logger=logger,
                    mp4_file=mp4_file,
                    fn=fn,
                    frame_numbers=frame_numbers,
                    frame_dates=frame_dates,
                    camera_name=camera_name,
                    output_dir=dst_dir,
                    video_writer=video_writer,
                    frame_width=frame_width,
                    frame_height=frame_height,
                    write_csv=False
                )
                all_frame_data.extend(frame_data)

            except Exception as e:
                logger.error(f"Error processing {mp4_file}: {e}")
                continue

        if video_writer:
            video_writer.release()

        # Write CSV — only frame_number column, timestamps via pytesseract later
        if all_frame_data:
            csv_file_path = dst_dir / f'{camera_name}_frame_data.csv'
            try:
                df = pd.DataFrame(all_frame_data)
                df.to_csv(csv_file_path, index=False)
                logger.info(f"Saved frame data to {csv_file_path}")
            except Exception as e:
                logger.error(f"Error saving CSV: {e}")

        # =====================================================================
        # STEP 3 — Transfer output to remote server
        # =====================================================================
        try:
            output_video_path = dst_dir / f'{camera_name}_output_video.mp4'
            csv_file_path = dst_dir / f'{camera_name}_frame_data.csv'

            # Check both output files exist
            if not output_video_path.exists():
                logger.error(f"Output video not found: {output_video_path}")
                continue
            if not csv_file_path.exists():
                logger.error(f"CSV not found: {csv_file_path}")
                continue

            remote_dir = (Path(cfg.ssh.pylos.remote_dir_base)
                          / camera_name
                          / str(cfg.NVR.year)
                          / str(cfg.NVR.month)
                          / str(cfg.NVR.day))

            # Create remote directory
            mkdir_cmd = (f"ssh {cfg.ssh.pylos.remote_user}@{cfg.ssh.pylos.remote_host}"
                         f" 'mkdir -p {remote_dir}'")
            os.system(mkdir_cmd)

            nvr.transfer_data_local_remote(
                logger=logger,
                local_dir=str(output_video_path),
                remote_user=cfg.ssh.pylos.remote_user,
                remote_host=cfg.ssh.pylos.remote_host,
                remote_dir=str(remote_dir)
            )

            nvr.transfer_data_local_remote(
                logger=logger,
                local_dir=str(csv_file_path),
                remote_user=cfg.ssh.pylos.remote_user,
                remote_host=cfg.ssh.pylos.remote_host,
                remote_dir=str(remote_dir)
            )

        except Exception as e:
            logger.error(f"Error transferring data for {camera_name}: {e}")
            continue


if __name__ == "__main__":
    main()
