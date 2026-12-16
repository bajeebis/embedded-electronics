
import cv2
import requests
import numpy as np
import os
import time



# ==================================================
# CONFIGURATION
# ==================================================

STREAM_URL = "http://192.168.254.130:81/stream"
REFERENCE_FOLDER = "references"

FRAME_INTERVAL = 1.5
FRAME_WIDTH = 640

ORB_FEATURES = 500
RATIO_THRESHOLD = 0.75

MIN_GOOD_MATCHES = 12
MIN_INLIERS = 8

DETECTION_COOLDOWN = 3.0

CONNECT_TIMEOUT = 5
READ_TIMEOUT = 20

MAX_BUFFER_SIZE = 2_000_000



# ==================================================
# INIT
# ==================================================

orb = cv2.ORB_create(nfeatures=ORB_FEATURES)
matcher = cv2.BFMatcher(cv2.NORM_HAMMING)



# ==================================================
# FUNCTIONS
# ==================================================

# MJPEG CAMERA STREAM #
def camera_frames():

    session = requests.Session()

    reconnect_delay = 2
    max_reconnect_delay = 15

    while True:

        response = None

        try:

            print("\nConnecting to ESP32-CAM...")

            response = session.get(
                STREAM_URL,
                stream=True,
                timeout=(10, 60),
                headers={
                    "Accept": "multipart/x-mixed-replace",
                    "Connection": "keep-alive"
                }
            )

            response.raise_for_status()

            print("Camera connected!")
            print(
                "Content-Type:",
                response.headers.get("Content-Type")
            )

            # Reset delay after successful connection
            reconnect_delay = 2

            buffer = bytearray()

            for chunk in response.iter_content(
                chunk_size=4096
            ):

                if not chunk:
                    continue

                buffer.extend(chunk)

                while True:

                    # Find JPEG start marker
                    start = buffer.find(b"\xff\xd8")

                    if start == -1:

                        if len(buffer) > 1:
                            del buffer[:-1]

                        break

                    # Remove data before JPEG
                    if start > 0:
                        del buffer[:start]

                    # Find JPEG end marker
                    end = buffer.find(b"\xff\xd9", 2)

                    if end == -1:
                        break

                    # Extract JPEG
                    jpg = bytes(buffer[:end + 2])

                    del buffer[:end + 2]

                    # Decode image
                    frame = cv2.imdecode(
                        np.frombuffer(
                            jpg,
                            dtype=np.uint8
                        ),
                        cv2.IMREAD_COLOR
                    )

                    if frame is not None:
                        yield frame

                # Protect against memory overflow
                if len(buffer) > MAX_BUFFER_SIZE:

                    print(
                        "JPEG buffer exceeded limit. "
                        "Resetting stream."
                    )

                    raise ConnectionError(
                        "JPEG buffer overflow"
                    )

        except requests.exceptions.Timeout as e:

            print("\nCamera timeout:", e)

        except requests.exceptions.ConnectionError as e:

            print("\nCamera connection lost:", e)

        except requests.exceptions.RequestException as e:

            print("\nHTTP streaming error:", e)

        except Exception as e:

            print("\nUnexpected stream error:", e)

        finally:

            if response is not None:
                response.close()

        print(
            f"Reconnecting in {reconnect_delay} seconds..."
        )

        time.sleep(reconnect_delay)

        reconnect_delay = min(
            reconnect_delay * 2,
            max_reconnect_delay
        )



# LOAD REFERENCE IMAGES #
def load_references():

    references = {}

    if not os.path.isdir(REFERENCE_FOLDER):
        print("Reference folder does not exist!")
        return references

    for filename in os.listdir(REFERENCE_FOLDER):

        path = os.path.join(
            REFERENCE_FOLDER,
            filename
        )

        image = cv2.imread(path)

        if image is None:
            continue

        gray = cv2.cvtColor(
            image,
            cv2.COLOR_BGR2GRAY
        )

        keypoints, descriptors = orb.detectAndCompute(
            gray,
            None
        )

        if descriptors is None or len(descriptors) < 2:
            print("Skipping:", filename)
            continue

        references[filename] = (
            keypoints,
            descriptors
        )

        print(
            f"Loaded {filename}: "
            f"{len(keypoints)} features"
        )

    return references



# IMAGE COMPARISON #
def compare_images(
    frame_keypoints,
    frame_descriptors,
    reference
):

    ref_keypoints, ref_descriptors = reference

    if frame_descriptors is None:
        return 0, 0

    if len(frame_descriptors) < 2:
        return 0, 0

    matches = matcher.knnMatch(
        frame_descriptors,
        ref_descriptors,
        k=2
    )

    good_matches = []

    for pair in matches:

        if len(pair) < 2:
            continue

        m, n = pair

        if m.distance < RATIO_THRESHOLD * n.distance:
            good_matches.append(m)

    if len(good_matches) < MIN_GOOD_MATCHES:
        return len(good_matches), 0

    src_points = np.float32([
        frame_keypoints[m.queryIdx].pt
        for m in good_matches
    ]).reshape(-1, 1, 2)

    dst_points = np.float32([
        ref_keypoints[m.trainIdx].pt
        for m in good_matches
    ]).reshape(-1, 1, 2)

    try:

        _, mask = cv2.findHomography(
            src_points,
            dst_points,
            cv2.RANSAC,
            5.0
        )

    except cv2.error:
        return len(good_matches), 0

    if mask is None:
        return len(good_matches), 0

    inliers = int(mask.sum())

    return len(good_matches), inliers



# DETECTION HANDLER #
def on_detection(filename, confidence):

    print(
        f"\nDETECTED: {filename} "
        f"| Inliers: {confidence}\n"
    )

    # Your custom action goes here.
    # Example:
    # GPIO.output(LED_PIN, GPIO.HIGH)



# ==================================================
# MAIN
# ==================================================

def main():

    references = load_references()

    if not references:

        print("No valid reference images found!")
        return

    print("\nStarting ESP32-CAM recognition...")
    print("Press Q to quit.\n")

    last_detection = {}

    last_process_time = 0

    try:

        for frame in camera_frames():

            now = time.monotonic()

            # Process only every FRAME_INTERVAL seconds
            if now - last_process_time < FRAME_INTERVAL:
                continue

            last_process_time = now

            # Resize frame
            height, width = frame.shape[:2]

            if width > FRAME_WIDTH:

                new_height = int(
                    height * FRAME_WIDTH / width
                )

                frame = cv2.resize(
                    frame,
                    (FRAME_WIDTH, new_height),
                    interpolation=cv2.INTER_AREA
                )

            # Convert to grayscale
            gray = cv2.cvtColor(
                frame,
                cv2.COLOR_BGR2GRAY
            )

            # Extract ORB features
            frame_keypoints, frame_descriptors = (
                orb.detectAndCompute(gray, None)
            )

            best_match = None
            best_confidence = 0

            # Compare against references
            for filename, reference in references.items():

                good, inliers = compare_images(
                    frame_keypoints,
                    frame_descriptors,
                    reference
                )

                print(
                    f"{filename}: "
                    f"matches={good}, "
                    f"inliers={inliers}"
                )

                if (
                    good >= MIN_GOOD_MATCHES
                    and inliers >= MIN_INLIERS
                    and inliers > best_confidence
                ):

                    best_match = filename
                    best_confidence = inliers

            # Detection cooldown
            if best_match is not None:

                now = time.monotonic()

                last_time = last_detection.get(
                    best_match,
                    0
                )

                if now - last_time >= DETECTION_COOLDOWN:

                    on_detection(
                        best_match,
                        best_confidence
                    )

                    last_detection[best_match] = now

            # Display camera
            cv2.imshow("ESP32-CAM Recognition", frame)

            if cv2.waitKey(1) & 0xFF == ord("q"):
                break

    except KeyboardInterrupt:

        print("\nStopping...")

    finally:

        cv2.destroyAllWindows()
        print("Program stopped.")



if __name__ == "__main__":
    main()
