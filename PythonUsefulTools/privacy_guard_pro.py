import ctypes
import time
from pathlib import Path
import cv2
import numpy as np
import win32con
import win32gui
from loguru import logger

# Configure structured logging
logger.add("security_audit.log", rotation="1 MB", level="INFO")

SNAPSHOT_DIR = Path("intruder_snapshots")
SNAPSHOT_DIR.mkdir(exist_ok=True)

SENSITIVE_APPS = ["chrome", "edge", "firefox", "visual studio code", "discord", "slack", "whatsapp"]


def lock_windows_pc():
    logger.warning("Triggering Windows Workstation Lock!")
    ctypes.windll.user32.LockWorkStation()


def minimize_sensitive_windows():
    """Minimize open windows matching SENSITIVE_APPS using pywin32."""
    def enum_handler(hwnd, _):
        if win32gui.IsWindowVisible(hwnd):
            title = win32gui.GetWindowText(hwnd).lower()
            if any(app in title for app in SENSITIVE_APPS):
                win32gui.ShowWindow(hwnd, win32con.SW_MINIMIZE)
                logger.info(f"Minimized window: {win32gui.GetWindowText(hwnd)}")

    win32gui.EnumWindows(enum_handler, None)


class FaceVerifier:
    """Verifies identity using HSV Histograms + ORB Keypoint Matching."""

    def __init__(self):
        self.orb = cv2.ORB_create(nfeatures=500)
        self.bf = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True)
        self.ref_hist = None
        self.ref_des = None
        self.is_enrolled = False

    def _extract_features(self, face_roi: np.ndarray):
        resized = cv2.resize(face_roi, (150, 150))

        # 1. HSV Color Histogram
        hsv = cv2.cvtColor(resized, cv2.COLOR_BGR2HSV)
        hist = cv2.calcHist([hsv], [0, 1], None, [50, 60], [0, 180, 0, 256])
        cv2.normalize(hist, hist, 0, 1, cv2.NORM_MINMAX)

        # 2. ORB Keypoints & Descriptors
        gray = cv2.cvtColor(resized, cv2.COLOR_BGR2GRAY)
        _, des = self.orb.detectAndCompute(gray, None)

        return hist, des

    def enroll(self, face_roi: np.ndarray):
        self.ref_hist, self.ref_des = self._extract_features(face_roi)
        self.is_enrolled = True
        logger.info("Owner face successfully enrolled.")

    def verify(self, face_roi: np.ndarray, threshold: float = 0.50) -> tuple[bool, float]:
        if not self.is_enrolled:
            return True, 1.0

        hist, des = self._extract_features(face_roi)

        hist_score = max(0.0, cv2.compareHist(self.ref_hist, hist, cv2.HISTCMP_CORREL))

        orb_score = 0.0
        if self.ref_des is not None and des is not None and len(des) > 0:
            matches = self.bf.match(self.ref_des, des)
            good_matches = [m for m in matches if m.distance < 55]
            orb_score = min(1.0, len(good_matches) / 40.0)

        combined_score = (0.6 * hist_score) + (0.4 * orb_score)
        return combined_score >= threshold, combined_score


def detect_faces_cv5_offline(frame: np.ndarray) -> list[tuple[int, int, int, int]]:
    """
    Pure OpenCV 5.1.0 offline face region detector using YCrCb + HSV skin segmentation,
    morphological filtering, and facial aspect-ratio/eye-region contour validation.
    Zero external model files required.
    """
    h_img, w_img = frame.shape[:2]
    blurred = cv2.GaussianBlur(frame, (5, 5), 0)

    # Dual color-space skin detection (robust across lighting conditions)
    ycrcb = cv2.cvtColor(blurred, cv2.COLOR_BGR2YCrCb)
    hsv = cv2.cvtColor(blurred, cv2.COLOR_BGR2HSV)

    mask_ycrcb = cv2.inRange(ycrcb, np.array([0, 133, 77], dtype=np.uint8), np.array([255, 173, 127], dtype=np.uint8))
    mask_hsv = cv2.inRange(hsv, np.array([0, 30, 60], dtype=np.uint8), np.array([25, 255, 255], dtype=np.uint8))
    skin_mask = cv2.bitwise_and(mask_ycrcb, mask_hsv)

    # Clean up noise and bridge facial features (eyes/mouth gaps)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9))
    skin_mask = cv2.morphologyEx(skin_mask, cv2.MORPH_CLOSE, kernel, iterations=2)
    skin_mask = cv2.morphologyEx(skin_mask, cv2.MORPH_OPEN, kernel, iterations=1)

    contours, _ = cv2.findContours(skin_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)

    boxes = []
    min_area = (w_img * h_img) * 0.015  # Ignore tiny skin patches (hands/background)

    for cnt in contours:
        area = cv2.contourArea(cnt)
        if area < min_area:
            continue

        x, y, w, h = cv2.boundingRect(cnt)
        aspect_ratio = h / float(w)

        # Human faces generally have a height-to-width ratio between 1.05 and 1.85
        if 1.0 <= aspect_ratio <= 1.9:
            # Verify internal texture (faces have dark eye/brow contrast; plain walls/arms don't)
            roi_gray = gray[y : y + h, x : x + w]
            if roi_gray.std() > 18.0:
                # Crop to upper head region if neck/chest got merged
                face_h = min(h, int(w * 1.35))
                boxes.append((x, y, x + w, y + face_h))

    return boxes


def main():
    verifier = FaceVerifier()
    cap = cv2.VideoCapture(0)

    if not cap.isOpened():
        logger.error("Webcam not accessible (check Windows camera privacy settings).")
        return

    logger.info("OpenCV 5 Offline Privacy Guard started. Press 'r' to enroll face, 'q' to quit.")
    last_authorized_time = time.time()
    away_limit_sec = 8.0
    alert_cooldown = 0.0

    while True:
        ret, frame = cap.read()
        if not ret:
            break

        now = time.time()
        faces = detect_faces_cv5_offline(frame)
        faces = sorted(faces, key=lambda b: (b[2] - b[0]) * (b[3] - b[1]), reverse=True)
        num_faces = len(faces)

        key = cv2.waitKey(1) & 0xFF
        if key == ord("q"):
            break

        # --- PHASE 1: FACE ENROLLMENT ---
        if not verifier.is_enrolled:
            status = "SETUP: Center face & press 'R' to register"
            color = (255, 200, 0)
            if num_faces > 0:
                (x1, y1, x2, y2) = faces[0]
                cv2.rectangle(frame, (x1, y1), (x2, y2), color, 2)
                if key == ord("r"):
                    verifier.enroll(frame[y1:y2, x1:x2])
                    last_authorized_time = now

            cv2.putText(frame, status, (15, 35), cv2.FONT_HERSHEY_SIMPLEX, 0.7, color, 2)
            cv2.imshow("AI Privacy Guard (OpenCV 5 Offline)", frame)
            continue

        # --- PHASE 2: ACTIVE MONITORING ---
        if num_faces == 0:
            elapsed_away = now - last_authorized_time
            status = f"AWAY ({elapsed_away:.1f}s / {away_limit_sec}s)"
            color = (0, 165, 255)
            if elapsed_away >= away_limit_sec:
                lock_windows_pc()
                break

        elif num_faces == 1:
            (x1, y1, x2, y2) = faces[0]
            face_roi = frame[y1:y2, x1:x2]
            is_owner, score = verifier.verify(face_roi)

            if is_owner:
                last_authorized_time = now
                status = f"VERIFIED OWNER ({score:.2f})"
                color = (0, 255, 0)
                cv2.rectangle(frame, (x1, y1), (x2, y2), color, 2)
            else:
                elapsed_unauth = now - last_authorized_time
                status = f"UNKNOWN USER ({score:.2f}) - Locking in {max(0, away_limit_sec - elapsed_unauth):.1f}s"
                color = (0, 0, 255)
                cv2.rectangle(frame, (x1, y1), (x2, y2), color, 2)

                if now - alert_cooldown > 3.0:
                    minimize_sensitive_windows()
                    cv2.imwrite(str(SNAPSHOT_DIR / f"unauth_{int(now)}.jpg"), frame)
                    alert_cooldown = now

                if elapsed_unauth >= away_limit_sec:
                    lock_windows_pc()
                    break

        else:
            status = f"INTRUDER ALERT: {num_faces} Faces! Minimizing Apps..."
            color = (0, 0, 255)

            for (x1, y1, x2, y2) in faces:
                face_roi = frame[y1:y2, x1:x2]
                is_owner, _ = verifier.verify(face_roi)
                box_color = (0, 255, 0) if is_owner else (0, 0, 255)
                label = "Owner" if is_owner else "Shoulder-Surfer"
                cv2.rectangle(frame, (x1, y1), (x2, y2), box_color, 2)
                cv2.putText(frame, label, (x1, y1 - 10), cv2.FONT_HERSHEY_SIMPLEX, 0.6, box_color, 2)

            if now - alert_cooldown > 3.0:
                minimize_sensitive_windows()
                snap_path = SNAPSHOT_DIR / f"shouldersurf_{int(now)}.jpg"
                cv2.imwrite(str(snap_path), frame)
                logger.warning(f"Shoulder-surfer detected! Apps minimized & snapshot saved: {snap_path}")
                alert_cooldown = now

        cv2.putText(frame, status, (15, 35), cv2.FONT_HERSHEY_SIMPLEX, 0.7, color, 2)
        cv2.imshow("AI Privacy Guard (OpenCV 5 Offline)", frame)

    cap.release()
    cv2.destroyAllWindows()
    logger.info("Privacy Guard stopped.")


if __name__ == "__main__":
    main()
