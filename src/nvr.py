from datetime import datetime, timedelta, timezone
from pathlib import Path
import warnings
from typing import List, Tuple
import cv2
import pandas as pd
import logging
import sys
import subprocess
import re
from natsort import natsorted

# Hydra and OmegaConf imports
from omegaconf import DictConfig

sys.path.append(str(Path(__file__).parent.parent.absolute()))

# Custom imports
import utils as utils

# Ignore warnings
warnings.filterwarnings("ignore")

# Path to the remux binary
REMUX_BIN = "/volume1/tools/remux"

# get the path of the current file
root_dir = Path(__file__).parent.parent.absolute()


def convert_single_camera_remux(cfg: DictConfig,
                                 logger: logging.Logger,
                                 year: int,
                                 month: int,
                                 day: int,
                                 camera_name: str,
                                 cam_mac_address: str) -> None:
    """
    Convert .ubv files to .mp4 using the remux tool.
    Replaces the old ubnt_ubvexport approach.
    """
    src_dir = Path(cfg.NVR.src_dir) / str(year) / f"{month:02}" / f"{day:02}"
    dst_dir = Path(root_dir) / cfg.NVR.dst_dir / f"{year}-{month:02}-{day:02}" / camera_name

    utils.log_separator(logger)
    logger.info(f"::: Converting camera {camera_name} (MAC: {cam_mac_address}) :::")
    logger.info(f"Source directory: {src_dir}")
    logger.info(f"Destination directory: {dst_dir}")
    utils.log_separator(logger)

    if not dst_dir.exists():
        dst_dir.mkdir(parents=True)

    # Find all rotating .ubv files for this camera
    search_pattern = f"{cam_mac_address}_0_rotating*.ubv"
    ubv_files = sorted(src_dir.glob(search_pattern))

    if not ubv_files:
        logger.warning(f"No .ubv files found for {camera_name} in {src_dir}")
        return

    logger.info(f"Found {len(ubv_files)} .ubv files for {camera_name}")

    for ubv_file in ubv_files:
        logger.info(f"Remuxing {ubv_file.name}...")
        result = subprocess.run(
            [REMUX_BIN, "--output-folder", str(dst_dir), "--with-audio=false", str(ubv_file)],
            capture_output=True,
            text=True
        )

        if result.returncode != 0:
            logger.error(f"remux failed for {ubv_file.name}:\n{result.stderr}")
        else:
            logger.info(f"Successfully remuxed {ubv_file.name}")


def find_mp4_files(src_dir: Path) -> List[str]:
    """Find all remuxed .mp4 files in the source directory, sorted naturally."""
    return [str(f) for f in natsorted(src_dir.rglob("*.mp4"))]


def process_frame_data_from_mp4(mp4_file: str, interval_minutes: int = 2) -> Tuple[List[int], List[str]]:
    """
    Derive frame numbers from a remuxed MP4 file.
    Since remux produces 1fps video, frame N = N seconds after start time.
    Samples every interval_minutes (default 2 min = every 120 frames).

    Returns:
        frame_numbers: list of frame indices to extract
        frame_dates: list of 'none' strings (timestamps extracted later via pytesseract)
    """
    # Get total frame count
    cap = cv2.VideoCapture(mp4_file)
    if not cap.isOpened():
        raise ValueError(f"Could not open video: {mp4_file}")

    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    cap.release()

    if total_frames <= 0:
        raise ValueError(f"No frames found in {mp4_file}")

    # Sample every interval_minutes * 60 frames (1fps video)
    interval_frames = interval_minutes * 60
    frame_numbers = list(range(0, total_frames, interval_frames))

    # Timestamps will be extracted later via pytesseract — store 'none' for now
    frame_dates = ['none'] * len(frame_numbers)

    return frame_numbers, frame_dates


def extract_frames_to_video_and_csv(logger: logging.Logger,
                                     mp4_file: str,
                                     fn: int,
                                     frame_numbers: List[int],
                                     frame_dates: List[str],
                                     camera_name: str,
                                     output_dir: str,
                                     video_writer: cv2.VideoWriter = None,
                                     frame_width: int = None,
                                     frame_height: int = None,
                                     write_csv: bool = True) -> Tuple[int, cv2.VideoWriter, int, int, List]:
    """
    Extract frames from MP4 at specified frame numbers and write to output video.
    CSV contains only frame_number (timestamps extracted later via pytesseract).
    """
    cv2.setUseOptimized(True)

    video_capture = cv2.VideoCapture(mp4_file)
    if not video_capture.isOpened():
        logger.error(f"Could not open video: {mp4_file}")
        return fn, video_writer, frame_width, frame_height, []

    # Initialize dimensions
    if frame_width is None or frame_height is None:
        frame_width = int(video_capture.get(cv2.CAP_PROP_FRAME_WIDTH))
        frame_height = int(video_capture.get(cv2.CAP_PROP_FRAME_HEIGHT))

    # Initialize video writer
    if video_writer is None:
        output_video_path = Path(output_dir) / f'{camera_name}_output_video.mp4'
        fourcc = cv2.VideoWriter_fourcc(*'avc1')
        video_writer = cv2.VideoWriter(str(output_video_path), fourcc, 30, (frame_width, frame_height))
        if not video_writer.isOpened():
            logger.error("avc1 codec failed, falling back to mp4v")
            fourcc = cv2.VideoWriter_fourcc(*'mp4v')
            output_video_path = Path(output_dir) / f'{camera_name}_output_video.mp4'
            video_writer = cv2.VideoWriter(str(output_video_path), fourcc, 30, (frame_width, frame_height))

    csv_file_path = Path(output_dir) / f'{camera_name}_frame_data.csv'
    csv_exists = csv_file_path.exists()

    frame_data_list = []
    frame_data = sorted(zip(frame_numbers, frame_dates), key=lambda x: x[0])
    total_frames = len(frame_data)

    if total_frames == 0:
        logger.warning("No frames to extract")
        return fn, video_writer, frame_width, frame_height, []

    start_time = datetime.now()
    frames_processed = 0
    prev_frame_number = -1

    try:
        for frame_number, frame_date in frame_data:
            if prev_frame_number != frame_number - 1:
                video_capture.set(cv2.CAP_PROP_POS_FRAMES, int(frame_number))

            ret, frame = video_capture.read()
            prev_frame_number = frame_number

            if not ret:
                continue

            video_writer.write(frame)
            # CSV: only frame_number, no timestamp
            frame_data_list.append({'frame_number': fn, 'frame_date': 'missing'})
            fn += 1
            frames_processed += 1

    except Exception as e:
        logger.error(f"Error processing frames: {e}")

    finally:
        video_capture.release()

        if write_csv and frame_data_list:
            try:
                df = pd.DataFrame(frame_data_list)
                if csv_exists:
                    df.to_csv(csv_file_path, mode='a', header=False, index=False)
                else:
                    df.to_csv(csv_file_path, index=False)
                logger.info(f"Saved frame data to {csv_file_path}")
            except Exception as e:
                logger.error(f"Error saving CSV: {e}")

        elapsed = (datetime.now() - start_time).total_seconds()
        if elapsed > 0 and frames_processed > 0:
            logger.info(f"Performance: {frames_processed} frames in {elapsed:.2f}s ({frames_processed/elapsed:.2f} fps)")

    return fn, video_writer, frame_width, frame_height, frame_data_list


def transfer_data_local_remote(logger: logging.Logger,
                                local_dir: str,
                                remote_user: str,
                                remote_host: str,
                                remote_dir: str) -> None:
    """Transfer a file to a remote server via rsync over SSH."""
    rsync_command = [
        'rsync', '-avz', '--progress',
        '-e', 'ssh',
        local_dir,
        f'{remote_user}@{remote_host}:{remote_dir}',
    ]

    try:
        subprocess.run(rsync_command, check=True)
        logger.info(f"Transferred {local_dir} to {remote_user}@{remote_host}:{remote_dir}")
    except subprocess.CalledProcessError as e:
        logger.error(f"Transfer failed for {local_dir}: {e}")


def transfer_camera_files_to_nvr2(cfg: DictConfig,
                                   logger: logging.Logger,
                                   year: int,
                                   month: int,
                                   day: int,
                                   camera_macs_to_transfer: List[str]) -> None:
    """Transfer specific camera .ubv files to NVR2 via rsync."""
    src_dir = Path(cfg.NVR.src_dir) / str(year) / f"{month:02}" / f"{day:02}"
    remote_user = cfg.ssh.NVR2.remote_user
    remote_host = cfg.ssh.NVR2.remote_host
    remote_dir_base = cfg.ssh.NVR2.remote_dir_base
    remote_dir = f"{remote_dir_base}/{year}/{month:02}/{day:02}"

    mkdir_cmd = f"ssh {remote_user}@{remote_host} 'mkdir -p {remote_dir}'"
    try:
        subprocess.run(mkdir_cmd, shell=True, check=True)
        logger.info(f"Created remote directory: {remote_dir}")
    except subprocess.CalledProcessError as e:
        logger.error(f"Failed to create remote directory: {e}")

    for cam_mac in camera_macs_to_transfer:
        search_pattern = f"{cam_mac}_0_rotating*.ubv"
        matching_files = list(src_dir.glob(search_pattern))

        if not matching_files:
            logger.warning(f"No files found for MAC {cam_mac} in {src_dir}")
            continue

        logger.info(f"Found {len(matching_files)} files for MAC {cam_mac}")

        for file_path in matching_files:
            try:
                rsync_command = [
                    'rsync', '-avz', '-P', '-e', 'ssh',
                    str(file_path),
                    f'{remote_user}@{remote_host}:{remote_dir}/',
                ]
                subprocess.run(rsync_command, check=True)
                logger.info(f"Transferred {file_path.name} to NVR2")
            except subprocess.CalledProcessError as e:
                logger.error(f"Failed to transfer {file_path.name}: {e}")

    logger.info("Completed transfer to NVR2")
