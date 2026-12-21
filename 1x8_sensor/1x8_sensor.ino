const int selectPins[4] = {19, 21, 22, 23};
const int signalPin = 34, drivePin = 14;

constexpr uint32_t SETTLE_US = 1000;       // tested good: 1 ms
constexpr uint32_t PERIOD_US = 10000;      // 100 Hz scan rate
constexpr uint32_t BAUD      = 921600;

uint32_t nextT = 0;
uint16_t seq = 0;

void setup() {
  Serial.begin(BAUD);
  for (int i = 0; i < 4; i++) pinMode(selectPins[i], OUTPUT);
  pinMode(drivePin, OUTPUT); digitalWrite(drivePin, HIGH);
  analogReadResolution(12);
  analogSetPinAttenuation(signalPin, ADC_11db);
  nextT = micros();
}

void loop() {
  while ((int32_t)(micros() - nextT) < 0) {}
  nextT += PERIOD_US;
  if ((int32_t)(micros() - nextT) > 5 * (int32_t)PERIOD_US) nextT = micros();
  uint32_t t = micros();

  uint16_t raw[8];
  for (int c = 0; c < 8; c++) {
    for (int b = 0; b < 4; b++) digitalWrite(selectPins[b], (c >> b) & 1);
    delayMicroseconds(SETTLE_US);
    analogRead(signalPin);                 // dummy read
    raw[c] = analogRead(signalPin);
  }

  uint8_t fb[21];
  fb[0] = 0xAA; fb[1] = 0x55;
  fb[2] = seq & 0xFF; fb[3] = seq >> 8;
  fb[4] = t & 0xFF; fb[5] = (t >> 8) & 0xFF; fb[6] = (t >> 16) & 0xFF; fb[7] = t >> 24;
  for (int i = 0; i < 4; i++) {
    uint16_t a = raw[2 * i] & 0xFFF, b = raw[2 * i + 1] & 0xFFF;
    fb[8 + 3 * i]  = a & 0xFF;
    fb[9 + 3 * i]  = (a >> 8) | ((b & 0xF) << 4);
    fb[10 + 3 * i] = b >> 4;
  }
  uint8_t x = 0;
  for (int i = 2; i < 20; i++) x ^= fb[i];
  fb[20] = x;
  Serial.write(fb, 21);
  seq++;
}