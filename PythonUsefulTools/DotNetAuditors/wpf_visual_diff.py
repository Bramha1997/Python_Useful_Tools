import cv2
import numpy as np

# Load 'before.png' and 'after.png' screenshots of your WPF window
img_before = cv2.imread("before.png")
img_after = cv2.imread("after.png")

if img_before is None or img_after is None:
    print("Save 'before.png' and 'after.png' screenshots in this folder first!")
    exit()

# Ensure both images are the exact same size
img_after = cv2.resize(img_after, (img_before.shape[1], img_before.shape[0]))

# Compute absolute pixel difference
diff = cv2.absdiff(img_before, img_after)
gray_diff = cv2.cvtColor(diff, cv2.COLOR_BGR2GRAY)
_, thresh = cv2.threshold(gray_diff, 25, 255, cv2.THRESH_BINARY)

# Highlight changed UI regions in bright red on the 'after' screenshot
highlighted = img_after.copy()
highlighted[thresh > 0] = [0, 0, 255]  # BGR Red

cv2.imwrite("wpf_ui_diff.png", highlighted)
print("Saved 'wpf_ui_diff.png' — any shifted or altered UI pixels are highlighted in red!")
