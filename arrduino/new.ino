#include <Arduino.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>

// ==================== CẤU HÌNH CHÂN VÀ THÔNG SỐ MÁY ====================
const uint8_t X_PINS[4] = {2, 3, 4, 5};
const uint8_t Y_PINS[4] = {6, 7, 8, 9};
const uint8_t Z_PINS[4] = {10, 11, 12, 13};

const bool INVERT_X = true;
const bool INVERT_Y = false;
const bool INVERT_Z = false;

const float STEPS_PER_MM_X = 86.92f;
const float STEPS_PER_MM_Y = 86.92f;
const float STEPS_PER_DEG_Z = 4096.0f / 360.0f;

// Vùng làm việc an toàn (mm)
const float MAX_X_MM = 65.0f;
const float MAX_Y_MM = 60.0f;

// Tham số tăng/giảm tốc vượt vùng cộng hưởng thấp của 28BYJ-48
const float MIN_STEP_FREQ = 130.0f;    // Khởi động nhanh qua vùng cộng hưởng 80-120 Hz (bước/s)
const float MAX_STEP_FREQ = 440.0f;    // Tốc độ tối đa mượt tới 300 mm/phút (bước/s)
const float ACCEL_STEPS_S2 = 950.0f;   // Gia tốc tăng/giảm tốc dứt khoát, không giật (bước/s^2)

// Bù khe hở đảo chiều thực tế (giảm mạnh để hết râu nhọn ở đầu chữ T, E)
const float BACKLASH_X_MM = 0.25f;
const float BACKLASH_Y_MM = 0.20f;
const float BACKLASH_FREQ = 180.0f;

// Tham số nâng/hạ bút 2 giai đoạn
const float PEN_LIFT_FREQ = 260.0f;
const float PEN_FAST_FREQ = 260.0f;
const float PEN_LAND_FREQ = 85.0f;     // Giảm chậm ở 18 độ cuối để ngòi bút chạm giấy êm
const float PEN_APPROACH_DEG = 18.0f;

const unsigned long IDLE_DISABLE_MS = 2000UL;
const uint8_t LINE_BUF_SIZE = 80;

const uint8_t HALF_STEP_SEQ[8][4] = {
  {1, 0, 0, 0},
  {1, 1, 0, 0},
  {0, 1, 0, 0},
  {0, 1, 1, 0},
  {0, 0, 1, 0},
  {0, 0, 1, 1},
  {0, 0, 0, 1},
  {1, 0, 0, 1}
};

struct Axis {
  uint8_t pins[4];
  bool invert;
  int8_t phase;
  long pos_steps;
  int8_t last_dir;
};

Axis axisX = {{2, 3, 4, 5}, INVERT_X, 0, 0, 0};
Axis axisY = {{6, 7, 8, 9}, INVERT_Y, 0, 0, 0};
Axis axisZ = {{10, 11, 12, 13}, INVERT_Z, 0, 0, 0};

uint8_t motionMode = 1;
float currentX = 0.0f;
float currentY = 0.0f;
float currentZDeg = 0.0f;
float currentFeed = 155.0f;
bool isRunning = false;
bool coilsEnergized = false;
unsigned long lastMotionMs = 0;

char lineBuf[LINE_BUF_SIZE];
uint8_t lineLen = 0;
bool lineOverflow = false;

void applyPhase(Axis &ax) {
  for (uint8_t i = 0; i < 4; i++) {
    digitalWrite(ax.pins[i], HALF_STEP_SEQ[ax.phase][i]);
  }
  coilsEnergized = true;
  lastMotionMs = millis();
}

void disableAllCoils() {
  for (uint8_t i = 0; i < 4; i++) {
    digitalWrite(axisX.pins[i], LOW);
    digitalWrite(axisY.pins[i], LOW);
    digitalWrite(axisZ.pins[i], LOW);
  }
  coilsEnergized = false;
}

void stepAxis(Axis &ax, int8_t dir) {
  if (dir == 0) return;
  int8_t actualDir = ax.invert ? -dir : dir;
  ax.phase = (ax.phase + actualDir) & 7;
  ax.pos_steps += dir;
  applyPhase(ax);
}

void sendStatusReport() {
  float mx = axisX.pos_steps / STEPS_PER_MM_X;
  float my = axisY.pos_steps / STEPS_PER_MM_Y;
  Serial.print(isRunning ? F("<Run|MPos:") : F("<Idle|MPos:"));
  Serial.print(mx, 3);
  Serial.print(',');
  Serial.print(my, 3);
  Serial.print(F(",0.000|FS:"));
  Serial.print(isRunning ? (int)currentFeed : 0);
  Serial.println(F(",0>"));
}

void pollRealtimeSerial() {
  while (Serial.available() > 0) {
    char c = (char)Serial.peek();
    if (c == '?') {
      Serial.read();
      sendStatusReport();
    } else {
      break;
    }
  }
}

void waitStepInterval(unsigned long &nextStepUs, unsigned long intervalUs) {
  nextStepUs += intervalUs;
  while ((long)(micros() - nextStepUs) < 0) {
    pollRealtimeSerial();
  }
}

void compensateBacklash(Axis &ax, int8_t newDir, float backlashMm, float stepsPerMm) {
  if (newDir == 0 || backlashMm <= 0.0f) return;
  if (ax.last_dir != 0 && newDir != ax.last_dir) {
    long compSteps = lroundf(backlashMm * stepsPerMm);
    unsigned long dt = (unsigned long)(1000000.0f / BACKLASH_FREQ);
    unsigned long nextUs = micros();
    for (long i = 0; i < compSteps; i++) {
      int8_t actualDir = ax.invert ? -newDir : newDir;
      ax.phase = (ax.phase + actualDir) & 7;
      applyPhase(ax);
      waitStepInterval(nextUs, dt);
    }
  }
  ax.last_dir = newDir;
}

void moveLinearSmooth(float targetX, float targetY, float feedMmMin) {
  long targetStepsX = lroundf(targetX * STEPS_PER_MM_X);
  long targetStepsY = lroundf(targetY * STEPS_PER_MM_Y);

  long dx = targetStepsX - axisX.pos_steps;
  long dy = targetStepsY - axisY.pos_steps;
  long absX = labs(dx);
  long absY = labs(dy);
  long totalSteps = (absX > absY) ? absX : absY;

  if (totalSteps == 0) {
    currentX = targetX;
    currentY = targetY;
    return;
  }

  int8_t dirX = (dx > 0) ? 1 : ((dx < 0) ? -1 : 0);
  int8_t dirY = (dy > 0) ? 1 : ((dy < 0) ? -1 : 0);

  isRunning = true;

  compensateBacklash(axisX, dirX, BACKLASH_X_MM, STEPS_PER_MM_X);
  compensateBacklash(axisY, dirY, BACKLASH_Y_MM, STEPS_PER_MM_Y);

  float distMm = hypotf(targetX - currentX, targetY - currentY);
  float targetFreq = MAX_STEP_FREQ;
  if (distMm > 0.001f && feedMmMin > 0.0f) {
    float durationSec = (distMm * 60.0f) / feedMmMin;
    targetFreq = (float)totalSteps / durationSec;
  }
  if (targetFreq > MAX_STEP_FREQ) targetFreq = MAX_STEP_FREQ;
  if (targetFreq < MIN_STEP_FREQ) targetFreq = MIN_STEP_FREQ;

  long accelSteps = (long)((targetFreq * targetFreq - MIN_STEP_FREQ * MIN_STEP_FREQ) / (2.0f * ACCEL_STEPS_S2));
  if (accelSteps < 0) accelSteps = 0;
  if (2L * accelSteps > totalSteps) {
    accelSteps = totalSteps / 2L;
  }

  long errX = totalSteps / 2L;
  long errY = totalSteps / 2L;
  unsigned long nextUs = micros();

  for (long i = 0; i < totalSteps; i++) {
    float freq = targetFreq;
    long rem = totalSteps - 1L - i;

    if (i < accelSteps) {
      freq = sqrtf(MIN_STEP_FREQ * MIN_STEP_FREQ + 2.0f * ACCEL_STEPS_S2 * (float)i);
    } else if (rem < accelSteps) {
      freq = sqrtf(MIN_STEP_FREQ * MIN_STEP_FREQ + 2.0f * ACCEL_STEPS_S2 * (float)rem);
    }
    if (freq < MIN_STEP_FREQ) freq = MIN_STEP_FREQ;
    if (freq > targetFreq) freq = targetFreq;

    errX -= absX;
    if (errX < 0) {
      errX += totalSteps;
      stepAxis(axisX, dirX);
    }

    errY -= absY;
    if (errY < 0) {
      errY += totalSteps;
      stepAxis(axisY, dirY);
    }

    unsigned long intervalUs = (unsigned long)(1000000.0f / freq);
    waitStepInterval(nextUs, intervalUs);
  }

  currentX = targetX;
  currentY = targetY;
  isRunning = false;
}

void movePenSegment(long targetStepsZ, float freq) {
  long dz = targetStepsZ - axisZ.pos_steps;
  if (dz == 0) return;
  int8_t dirZ = (dz > 0) ? 1 : -1;
  long count = labs(dz);
  unsigned long intervalUs = (unsigned long)(1000000.0f / freq);
  unsigned long nextUs = micros();
  for (long i = 0; i < count; i++) {
    stepAxis(axisZ, dirZ);
    waitStepInterval(nextUs, intervalUs);
  }
}

void movePenSmooth(float targetDeg) {
  if (targetDeg < 0.0f) targetDeg = 0.0f;
  if (targetDeg > 180.0f) targetDeg = 180.0f;

  long finalSteps = lroundf(targetDeg * STEPS_PER_DEG_Z);
  if (finalSteps == axisZ.pos_steps) {
    currentZDeg = targetDeg;
    return;
  }

  isRunning = true;
  if (targetDeg < currentZDeg && (currentZDeg - targetDeg) > PEN_APPROACH_DEG) {
    float midDeg = targetDeg + PEN_APPROACH_DEG;
    long midSteps = lroundf(midDeg * STEPS_PER_DEG_Z);
    movePenSegment(midSteps, PEN_FAST_FREQ);
    movePenSegment(finalSteps, PEN_LAND_FREQ);
  } else if (targetDeg < currentZDeg) {
    movePenSegment(finalSteps, PEN_LAND_FREQ);
  } else {
    movePenSegment(finalSteps, PEN_LIFT_FREQ);
  }
  currentZDeg = targetDeg;
  isRunning = false;
}

void processGcodeLine(char *raw) {
  char clean[LINE_BUF_SIZE];
  uint8_t outIdx = 0;
  bool inParen = false;
  for (uint8_t i = 0; raw[i] != '\0' && outIdx < LINE_BUF_SIZE - 1; i++) {
    char c = raw[i];
    if (c == ';') break;
    if (c == '(') { inParen = true; continue; }
    if (c == ')') { inParen = false; continue; }
    if (inParen) continue;
    if (c >= 'a' && c <= 'z') c = c - 'a' + 'A';
    clean[outIdx++] = c;
  }
  clean[outIdx] = '\0';

  char *p = clean;
  while (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n') p++;
  if (*p == '\0') {
    Serial.println(F("ok"));
    return;
  }

  bool hasG = false, hasM = false;
  int gVal = -1, mVal = -1;
  bool hasX = false, hasY = false, hasF = false, hasS = false, hasP = false;
  float valX = currentX, valY = currentY, valF = currentFeed, valS = currentZDeg, valP = 0.0f;

  while (*p != '\0') {
    while (*p == ' ' || *p == '\t') p++;
    if (*p == '\0') break;
    char letter = *p++;
    char *endPtr = nullptr;
    float num = strtod(p, &endPtr);
    if (endPtr == p) {
      Serial.println(F("error:20"));
      return;
    }
    p = endPtr;

    switch (letter) {
      case 'N': break;
      case 'G': hasG = true; gVal = (int)lroundf(num); break;
      case 'M': hasM = true; mVal = (int)lroundf(num); break;
      case 'X': hasX = true; valX = num; break;
      case 'Y': hasY = true; valY = num; break;
      case 'F': hasF = true; valF = num; break;
      case 'S': hasS = true; valS = num; break;
      case 'P': hasP = true; valP = num; break;
      default:
        Serial.println(F("error:20"));
        return;
    }
  }

  if (hasF) {
    if (valF <= 0.0f) {
      Serial.println(F("error:22"));
      return;
    }
    currentFeed = valF;
  }

  if (hasM) {
    if (mVal == 3) {
      if (hasS) movePenSmooth(valS);
      Serial.println(F("ok"));
      return;
    } else if (mVal == 5) {
      movePenSmooth(90.0f);
      Serial.println(F("ok"));
      return;
    } else if (mVal == 2 || mVal == 30) {
      Serial.println(F("ok"));
      return;
    } else {
      Serial.println(F("error:20"));
      return;
    }
  }

  if (hasG) {
    if (gVal == 0 || gVal == 1) {
      motionMode = (uint8_t)gVal;
    } else if (gVal == 4) {
      if (hasP && valP > 0.0f) {
        unsigned long waitMs = (unsigned long)(valP * 1000.0f);
        unsigned long startMs = millis();
        while (millis() - startMs < waitMs) {
          pollRealtimeSerial();
        }
      }
      Serial.println(F("ok"));
      return;
    } else if (gVal == 21 || gVal == 90 || gVal == 94) {
      Serial.println(F("ok"));
      return;
    } else if (gVal == 92) {
      if (hasX) {
        currentX = valX;
        axisX.pos_steps = lroundf(valX * STEPS_PER_MM_X);
      }
      if (hasY) {
        currentY = valY;
        axisY.pos_steps = lroundf(valY * STEPS_PER_MM_Y);
      }
      Serial.println(F("ok"));
      return;
    } else {
      Serial.println(F("error:20"));
      return;
    }
  }

  if (hasX || hasY) {
    if (valX < 0.0f || valX > MAX_X_MM || valY < 0.0f || valY > MAX_Y_MM) {
      Serial.println(F("error:15"));
      return;
    }
    moveLinearSmooth(valX, valY, currentFeed);
  }

  Serial.println(F("ok"));
}

void setup() {
  for (uint8_t i = 0; i < 4; i++) {
    pinMode(axisX.pins[i], OUTPUT);
    pinMode(axisY.pins[i], OUTPUT);
    pinMode(axisZ.pins[i], OUTPUT);
  }
  disableAllCoils();

  Serial.begin(115200);
  delay(50);
  Serial.println(F("Grbl 1.1h ['$' for help]"));
}

void loop() {
  while (Serial.available() > 0) {
    char c = (char)Serial.read();
    if (c == '?') {
      sendStatusReport();
      continue;
    }
    if (c == '\n' || c == '\r') {
      if (lineOverflow) {
        lineOverflow = false;
        lineLen = 0;
        Serial.println(F("error:11"));
      } else if (lineLen > 0) {
        lineBuf[lineLen] = '\0';
        lineLen = 0;
        processGcodeLine(lineBuf);
      }
    } else {
      if (lineLen < LINE_BUF_SIZE - 1) {
        lineBuf[lineLen++] = c;
      } else {
        lineOverflow = true;
      }
    }
  }

  if (coilsEnergized && !isRunning && (millis() - lastMotionMs >= IDLE_DISABLE_MS)) {
    disableAllCoils();
  }
}